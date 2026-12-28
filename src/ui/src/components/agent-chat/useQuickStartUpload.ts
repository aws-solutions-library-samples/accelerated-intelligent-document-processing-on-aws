// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { useCallback, useEffect, useRef, useState } from 'react';
import JSZip from 'jszip';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { generateClient } from '../../api/client-shim';
import { uploadDiscoveryZip } from '../../api/discovery-zip-upload';
import { startMultiDocDiscovery, listDiscoveryJobs, uploadDiscoveryDocument } from '../../graphql/generated';
import useSettingsContext from '../../contexts/settings';
import { describeServerText, UiError } from '../../hooks/utils/graphql-error';

const logger = new ConsoleLogger('useQuickStartUpload');
const client = generateClient();

const POLL_INTERVAL_MS = 5000;

const messages = defineMessages<{
  discoveryFailed: NoMessageValues;
  analyzing: NoMessageValues;
  packaging: NoMessageValues;
  uploadFailed: NoMessageValues;
  policyUnconfirmed: NoMessageValues;
  uploadHttpError: { readonly status: string; readonly statusText: string };
  uploadHttpStatus: { readonly status: string };
  noDiscoveryBucket: NoMessageValues;
  noUploadUrl: NoMessageValues;
  unsupportedUploadMethod: NoMessageValues;
  discoveryNotStarted: NoMessageValues;
}>({
  discoveryFailed: {
    id: 'agentChat.quickStartUpload.discoveryFailed',
    defaultMessage: 'Document discovery failed',
    description: 'Error under the Quick Start input when discovery of the attached documents failed and the server gave no reason.',
  },
  analyzing: {
    id: 'agentChat.quickStartUpload.analyzing',
    defaultMessage: 'Analyzing document',
    description:
      'Progress step under the Quick Start input while one attached document is analyzed, until the server reports its own step.',
  },
  packaging: {
    id: 'agentChat.quickStartUpload.packaging',
    defaultMessage: 'Packaging documents',
    description: 'Progress step under the Quick Start input while the attached documents are packaged for upload.',
  },
  uploadFailed: {
    id: 'agentChat.quickStartUpload.uploadFailed',
    defaultMessage: 'Upload failed',
    description: 'Error under the Quick Start input when uploading the attached documents failed with no error message.',
  },
  policyUnconfirmed: {
    id: 'agentChat.quickStartUpload.policyUnconfirmed',
    defaultMessage:
      "Discovery did not start because the configuration profile's settings could not be confirmed just now. Try again in a moment.",
    description:
      'Error under the Quick Start input when the server could not read, for a moment, whether the configuration profile may be processed, so discovery of the attached documents did not start; sending them again can succeed.',
  },
  uploadHttpError: {
    id: 'agentChat.quickStartUpload.uploadHttpError',
    defaultMessage: 'Upload failed: HTTP {status} {statusText}',
    description:
      "Error under the Quick Start input when the storage refused the upload of the attached documents. Keep HTTP as it is. {status} is the HTTP status code, such as 403; {statusText} is the storage's own short text for it, such as Forbidden, shown as it is.",
  },
  uploadHttpStatus: {
    id: 'agentChat.quickStartUpload.uploadHttpStatus',
    defaultMessage: 'Upload failed: HTTP {status}',
    description:
      'Error under the Quick Start input when the storage refused the upload of the attached documents and gave no text. Keep HTTP as it is. {status} is the HTTP status code, such as 403.',
  },
  noDiscoveryBucket: {
    id: 'agentChat.quickStartUpload.noDiscoveryBucket',
    defaultMessage: 'Discovery bucket is not configured',
    description:
      'Error under the Quick Start input when the deployment has no storage bucket for document discovery, so the attached document cannot be uploaded. "Discovery" is the name of the feature that finds the document classes.',
  },
  noUploadUrl: {
    id: 'agentChat.quickStartUpload.noUploadUrl',
    defaultMessage: 'Failed to get an upload URL',
    description: 'Error under the Quick Start input when the server gave no address to upload the attached document to.',
  },
  unsupportedUploadMethod: {
    id: 'agentChat.quickStartUpload.unsupportedUploadMethod',
    defaultMessage: 'Server returned an unsupported upload method',
    description:
      'Error under the Quick Start input when the server asked for a way of uploading the attached document that the UI does not support.',
  },
  discoveryNotStarted: {
    id: 'agentChat.quickStartUpload.discoveryNotStarted',
    defaultMessage: 'Failed to start document discovery',
    description:
      'Error under the Quick Start input when the server did not start the discovery of the attached documents and gave no reason.',
  },
});

export interface QuickStartUploadStatus {
  jobId: string | null;
  status: string;
  currentStep?: string;
  totalDocuments?: number;
  clustersFound?: number;
  discoveredClasses?: string;
  discoveredClassName?: string;
  reflectionReport?: string;
  errorMessage?: string;
}

interface DiscoveryJobRecord extends QuickStartUploadStatus {
  jobId: string;
  documentKey?: string;
}

export interface QuickStartUploadResult {
  jobId: string;
  classNames: string[];
  totalDocuments: number;
  clustersFound: number;
  configVersion: string;
}

/**
 * Whether discovery started on the attached documents. When it did not, `message` is
 * what the user is shown, `reason` the server's own words for the Quick Start agent, when it gave any
 * (English), and `retryable` says that sending the documents again can succeed.
 */
export type QuickStartUploadOutcome = { started: true } | { started: false; message: string; reason?: string; retryable: boolean };

/** The errorType of the refusal discovery answers with a 503 when it cannot confirm, for a moment, whether the profile may be processed. */
export const POLICY_UNCONFIRMED_ERROR_TYPE = 'HookOnlyPolicyUnconfirmed';

/**
 * The message and errorType of a failed request. The REST client rejects with the
 * dispatcher's body, `{ errors: [{ message, errorType }] }`, not with an Error, so that
 * shape is read first, as the Discovery panel does.
 */
export const refusalOf = (err: unknown): { message?: string; errorType?: string } => {
  const first = (err as { errors?: { message?: unknown; errorType?: unknown }[] } | null | undefined)?.errors?.[0];
  if (first) {
    return {
      message: typeof first.message === 'string' && first.message ? first.message : undefined,
      errorType: typeof first.errorType === 'string' ? first.errorType : undefined,
    };
  }
  if (err instanceof Error && err.message) return { message: err.message };
  return {};
};

interface UseQuickStartUploadArgs {
  onComplete?: (result: QuickStartUploadResult) => void;
  onError?: (message: string) => void;
}

const TERMINAL = ['COMPLETED', 'FAILED'];

const toZip = async (files: File[]): Promise<File> => {
  if (files.length === 1 && files[0].name.toLowerCase().endsWith('.zip')) {
    return files[0];
  }
  const zip = new JSZip();
  files.forEach((file) => zip.file(file.name, file));
  const blob = await zip.generateAsync({ type: 'blob' });
  return new File([blob], `quick-start-${Date.now()}.zip`, { type: 'application/zip' });
};

// A single non-zip document goes through the single-document discovery path
// (uploadDiscoveryDocument) so it lands on the Single Document tab; anything
// else (multiple files, or a pre-zipped bundle) uses multi-doc discovery.
const isSingleDocUpload = (files: File[]): boolean => files.length === 1 && !files[0].name.toLowerCase().endsWith('.zip');

const postFileToPresignedUrl = async (file: File, presignedUrl: string): Promise<void> => {
  const presignedPost = JSON.parse(presignedUrl) as { url: string; fields: Record<string, string> };
  const formData = new FormData();
  Object.entries(presignedPost.fields).forEach(([key, value]) => formData.append(key, value));
  formData.append('file', file);
  const postResult = await fetch(presignedPost.url, { method: 'POST', body: formData });
  if (!postResult.ok) {
    const status = String(postResult.status);
    throw postResult.statusText
      ? new UiError(messages.uploadHttpError, { status, statusText: postResult.statusText })
      : new UiError(messages.uploadHttpStatus, { status });
  }
};

const parseClassNames = (discoveredClasses?: string): string[] => {
  if (!discoveredClasses) return [];
  try {
    const parsed = JSON.parse(discoveredClasses);
    if (Array.isArray(parsed)) {
      return parsed.map((c) => c.classification || c.class_name || c.$id).filter(Boolean);
    }
  } catch {
    logger.warn('Could not parse discoveredClasses');
  }
  return [];
};

const useQuickStartUpload = ({ onComplete, onError }: UseQuickStartUploadArgs = {}) => {
  const intl = useIntl();
  const { settings } = useSettingsContext();
  const [uploading, setUploading] = useState(false);
  const [status, setStatus] = useState<QuickStartUploadStatus | null>(null);
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const configVersionRef = useRef<string>('');

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => stopPolling(), [stopPolling]);

  // AppSync subscriptions were removed with the REST migration, so status is
  // tracked by polling listDiscoveryJobs and matching the job, mirroring the
  // discovery panels. Multi-doc jobs return a jobId up front; single-doc
  // uploads don't, so we match on the uploaded documentKey instead.
  const startPolling = useCallback(
    (match: (job: DiscoveryJobRecord) => boolean) => {
      stopPolling();
      const poll = async () => {
        try {
          const resp = await client.graphql({ query: listDiscoveryJobs });
          const jobs =
            (resp as { data?: { listDiscoveryJobs?: { DiscoveryJobs?: DiscoveryJobRecord[] } } })?.data?.listDiscoveryJobs?.DiscoveryJobs ||
            [];
          const update = jobs.find(match);
          if (!update) return;
          setStatus((prev) => ({ ...(prev || { jobId: update.jobId, status: 'QUEUED' }), ...update }));
          if (TERMINAL.includes(update.status)) {
            stopPolling();
            if (update.status === 'COMPLETED') {
              // Multi-doc jobs report an array of discovered classes;
              // single-doc jobs report one discoveredClassName.
              const classNames = update.discoveredClassName ? [update.discoveredClassName] : parseClassNames(update.discoveredClasses);
              onComplete?.({
                jobId: update.jobId,
                classNames,
                totalDocuments: update.totalDocuments || (update.discoveredClassName ? 1 : 0),
                clustersFound: update.clustersFound || 0,
                configVersion: configVersionRef.current,
              });
            } else {
              onError?.(update.errorMessage || intl.formatMessage(messages.discoveryFailed));
            }
          }
        } catch (err) {
          logger.error('Discovery status poll failed', err);
        }
      };
      pollTimerRef.current = setInterval(poll, POLL_INTERVAL_MS);
      void poll();
    },
    [onComplete, onError, stopPolling, intl],
  );

  const startSingleDocUpload = useCallback(
    async (file: File, configVersion: string) => {
      const bucket = settings.DiscoveryBucket as string | undefined;
      if (!bucket) {
        throw new UiError(messages.noDiscoveryBucket);
      }
      const uploadResponse = await client.graphql({
        query: uploadDiscoveryDocument,
        variables: {
          fileName: file.name,
          contentType: file.type,
          bucket,
          version: configVersion,
          discoveryType: 'classes',
        },
      });
      const uploadData = (
        uploadResponse as {
          data?: { uploadDiscoveryDocument?: { presignedUrl?: string; objectKey?: string; usePostMethod?: string } };
        }
      )?.data?.uploadDiscoveryDocument;
      if (!uploadData?.presignedUrl || !uploadData?.objectKey) {
        throw new UiError(messages.noUploadUrl);
      }
      if (uploadData.usePostMethod && uploadData.usePostMethod.toLowerCase() !== 'true') {
        throw new UiError(messages.unsupportedUploadMethod);
      }

      await postFileToPresignedUrl(file, uploadData.presignedUrl);

      // uploadDiscoveryDocument creates the job server-side but returns no
      // jobId, so track it by the uploaded object key.
      const objectKey = uploadData.objectKey;
      setStatus({ jobId: null, status: 'QUEUED', currentStep: intl.formatMessage(messages.analyzing) });
      startPolling((job) => job.documentKey === objectKey);
    },
    [settings.DiscoveryBucket, startPolling, intl],
  );

  const startMultiDocUpload = useCallback(
    async (files: File[], configVersion: string) => {
      const zipFile = await toZip(files);
      const objectKey = await uploadDiscoveryZip(zipFile, configVersion);

      const startResponse = await client.graphql({
        query: startMultiDocDiscovery,
        variables: {
          configVersion,
          zipFileName: zipFile.name,
          zipFileSize: zipFile.size,
          s3Prefix: objectKey,
        },
      });
      const job = (startResponse as { data?: { startMultiDocDiscovery?: QuickStartUploadStatus } })?.data?.startMultiDocDiscovery;
      if (!job?.jobId) {
        throw new UiError(messages.discoveryNotStarted);
      }
      setStatus({ ...job });
      const jobId = job.jobId;
      startPolling((j) => j.jobId === jobId);
    },
    [startPolling],
  );

  const startUpload = useCallback(
    async (files: File[], configVersion: string): Promise<QuickStartUploadOutcome> => {
      if (!files.length) {
        return { started: false, message: '', retryable: false };
      }
      configVersionRef.current = configVersion;
      setUploading(true);
      setStatus({ jobId: null, status: 'PREPARING', currentStep: intl.formatMessage(messages.packaging) });
      try {
        if (isSingleDocUpload(files)) {
          await startSingleDocUpload(files[0], configVersion);
        } else {
          await startMultiDocUpload(files, configVersion);
        }
        return { started: true };
      } catch (err) {
        const refusal = refusalOf(err);
        const retryable = refusal.errorType === POLICY_UNCONFIRMED_ERROR_TYPE;
        // The screen shows an error raised here in the UI's language; the agent's note keeps its English (reason).
        const message = retryable
          ? intl.formatMessage(messages.policyUnconfirmed)
          : (err instanceof UiError ? err.wordedWith(intl) : refusal.message && describeServerText(refusal.message, intl)) ||
            intl.formatMessage(messages.uploadFailed);
        logger.error('startUpload failed', err);
        setStatus(null);
        onError?.(message);
        return { started: false, message, reason: refusal.message, retryable };
      } finally {
        setUploading(false);
      }
    },
    [startSingleDocUpload, startMultiDocUpload, onError, intl],
  );

  const reset = useCallback(() => {
    stopPolling();
    setStatus(null);
  }, [stopPolling]);

  return { startUpload, uploading, status, reset };
};

export default useQuickStartUpload;
