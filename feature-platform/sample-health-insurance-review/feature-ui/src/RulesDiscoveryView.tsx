// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Container,
  ExpandableSection,
  FileUpload,
  Header,
  SpaceBetween,
  StatusIndicator,
  Table,
} from '@cloudscape-design/components';
import type { StatusIndicatorProps } from '@cloudscape-design/components';

import {
  getPolicyClasses,
  graphqlErrorMessage,
  listRulesDiscoveryJobs,
  uploadDiscoveryDocument,
  uploadToS3,
  type DiscoveryJob,
  type PolicyClass,
} from './hostGraphql';
import {
  WordedError,
  errorText,
  defineMessages,
  type MessageDescriptor,
  type NoMessageValues,
  type TagFunction,
  type Text,
} from './i18n.generated';
import { messages as common } from './commonMessages';

const messages = defineMessages<{
  discoveryIntro: { readonly configVersion: string | number };
  discoveryTitle: NoMessageValues;
  uploadButton: NoMessageValues;
  dropzone: NoMessageValues;
  removeFile: { readonly position: string | number };
  showFewer: NoMessageValues;
  showMore: NoMessageValues;
  errorIcon: NoMessageValues;
  uploadConstraint: NoMessageValues;
  startDiscovery: NoMessageValues;
  phaseRequesting: NoMessageValues;
  phaseUploading: NoMessageValues;
  phaseStarted: NoMessageValues;
  noBucket: NoMessageValues;
  roleRequired: NoMessageValues;
  jobsTitle: NoMessageValues;
  jobsEmpty: NoMessageValues;
  rulesTitle: NoMessageValues;
  rulesReload: NoMessageValues;
  rulesDescription: { readonly configVersion: string | number };
  rulesEmpty: { readonly field: string | number; readonly code: TagFunction };
  policyRules: { readonly policyType: string | number; readonly count: number };
  unsupportedUpload: NoMessageValues;
}>({
  discoveryIntro: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.intro',
    defaultMessage: 'Upload a payer policy document of your own. The host runs Rules Discovery and writes the extracted validation rules into config version "{configVersion}".',
    description: 'Line under the title of the upload section of the Rules Discovery tab. {configVersion} is the name of a configuration version, such as sample-health-insurance-review: keep it as it is. The host is the web UI and the system behind it. A payer is the company that pays health insurance claims. Rules Discovery is a feature of the web UI: use the name the web UI uses for it.',
  },
  discoveryTitle: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.title',
    defaultMessage: 'Discover rules from a policy document',
    description: 'Title of the upload section of the Rules Discovery tab.',
  },
  uploadButton: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.uploadButton',
    defaultMessage: 'Choose policy PDF',
    description: 'Button of the file upload control of the Rules Discovery tab that opens the file picker. PDF is a file format.',
  },
  dropzone: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.dropzone',
    defaultMessage: 'Drop a policy PDF here',
    description: 'Text of the area of the Rules Discovery tab where the user can drop a file. PDF is a file format.',
  },
  removeFile: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.removeFile',
    defaultMessage: 'Remove file {position}',
    description: 'Accessible label (read by a screen reader) of the button that removes a file from the file upload control of the Rules Discovery tab. {position} is the position of the file, starting at 1.',
  },
  showFewer: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.showFewer',
    defaultMessage: 'Show fewer',
    description: 'Button of the file upload control of the Rules Discovery tab that shows fewer of the chosen files.',
  },
  showMore: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.showMore',
    defaultMessage: 'Show more',
    description: 'Button of the file upload control of the Rules Discovery tab that shows more of the chosen files.',
  },
  errorIcon: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.errorIcon',
    defaultMessage: 'Error',
    description: 'Accessible label (read by a screen reader) of the error icon of the file upload control of the Rules Discovery tab.',
  },
  uploadConstraint: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.uploadConstraint',
    defaultMessage: "A single PDF policy document, such as a payer's coding policy manual.",
    description: 'Hint under the file upload control of the Rules Discovery tab. PDF is a file format. A payer is the company that pays health insurance claims.',
  },
  startDiscovery: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.start',
    defaultMessage: 'Start rules discovery',
    description: 'Button of the Rules Discovery tab that uploads the chosen document and starts the discovery of rules.',
  },
  phaseRequesting: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.phaseRequesting',
    defaultMessage: 'Requesting upload…',
    description: 'Progress text next to the Start rules discovery button, while the page asks the host for permission to upload the document.',
  },
  phaseUploading: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.phaseUploading',
    defaultMessage: 'Uploading document to S3…',
    description: 'Progress text next to the Start rules discovery button, while the document is uploaded. S3 is the name of an Amazon storage service: keep S3.',
  },
  phaseStarted: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.phaseStarted',
    defaultMessage: 'Discovery job started. Refreshing…',
    description: 'Progress text next to the Start rules discovery button, after the upload: the discovery job started and the list of jobs is loading again.',
  },
  noBucket: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.noBucket',
    defaultMessage: 'No Discovery bucket available from the host.',
    description: 'Error on the Rules Discovery tab when the host did not give the name of the storage bucket for discovery uploads. A bucket is a storage location. The host is the web UI and the system behind it.',
  },
  roleRequired: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.roleRequired',
    defaultMessage: 'Rules Discovery requires the Admin or Author role. Ask an administrator to run discovery, or switch to an Admin/Author account.',
    description: 'Error on the Rules Discovery tab when the host refused the upload because of the user role. Admin and Author are the names of user roles: use the names the web UI shows for them. Rules Discovery is a feature of the web UI: use the name the web UI uses for it.',
  },
  jobsTitle: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.jobsTitle',
    defaultMessage: 'Rules discovery jobs',
    description: 'Title of the table of discovery jobs on the Rules Discovery tab.',
  },
  jobsEmpty: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.jobsEmpty',
    defaultMessage: 'No discovery jobs yet',
    description: 'Text of the empty table of discovery jobs on the Rules Discovery tab.',
  },
  rulesTitle: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.rulesTitle',
    defaultMessage: 'Discovered rules',
    description: 'Title of the section of the Rules Discovery tab that lists the validation rules defined in the configuration version.',
  },
  rulesReload: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.rulesReload',
    defaultMessage: 'Reload',
    description: 'Button of the Discovered rules section that reads the rules again.',
  },
  rulesDescription: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.rulesDescription',
    defaultMessage: 'Validation rules currently defined in config version "{configVersion}".',
    description: 'Line under the title of the Discovered rules section. {configVersion} is the name of a configuration version, such as sample-health-insurance-review: keep it as it is.',
  },
  rulesEmpty: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.rulesEmpty',
    defaultMessage: 'No policy classes in this config version yet. Run discovery above, or activate a config version that already defines <code>{field}</code>.',
    description: 'Text of the Discovered rules section when the configuration version defines no policy class. {field} is the name of a configuration field, shown as code: keep it as it is, and keep the tags <code> and </code> around it. Above means the upload section above on the same tab.',
  },
  policyRules: {
    id: 'extensions.sampleHealthInsuranceReview.discovery.policyRules',
    defaultMessage: '{policyType} ({count, plural, one {# rule} other {# rules}})',
    description: 'Heading of a policy class in the Discovered rules section. {policyType} is the name of the policy type: keep it as it is. {count} is the number of rules of the policy class, such as 5.',
  },
  unsupportedUpload: {
    id: 'extensions.sampleHealthInsuranceReview.errors.unsupportedUpload',
    defaultMessage: 'Host returned an unsupported upload method (expected POST).',
    description: 'Error on the Rules Discovery tab when the host asked for a kind of upload the page cannot do. POST is the name of an HTTP method: keep POST.',
  },
});

interface RulesDiscoveryViewProps {
  /** Discovery bucket name (from the feature API's /config route). */
  discoveryBucket: string | null;
  /** Config version the discovered policy classes are written into. */
  configVersion: string;
  enabled: boolean;
  text: Text;
}

const TERMINAL_OK = new Set(['COMPLETED', 'SUCCEEDED', 'SUCCESS']);
const TERMINAL_BAD = new Set(['FAILED', 'ERROR']);

function jobIndicator(status: string): StatusIndicatorProps.Type {
  if (TERMINAL_OK.has(status)) return 'success';
  if (TERMINAL_BAD.has(status)) return 'error';
  return 'in-progress';
}

const RulesDiscoveryView: React.FC<RulesDiscoveryViewProps> = ({
  discoveryBucket,
  configVersion,
  enabled,
  text,
}) => {
  const [files, setFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);
  // The step of the upload, as a message: worded at render.
  const [phase, setPhase] = useState<MessageDescriptor<NoMessageValues> | null>(null);
  // What went wrong: a message the page wrote, or the caught error. Worded at render.
  const [error, setError] = useState<
    { message: MessageDescriptor<NoMessageValues> } | { thrown: unknown } | null
  >(null);
  const [jobs, setJobs] = useState<DiscoveryJob[]>([]);
  const [policyClasses, setPolicyClasses] = useState<PolicyClass[]>([]);
  const [loadingRules, setLoadingRules] = useState(false);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const loadJobs = useCallback(async () => {
    try {
      setJobs(await listRulesDiscoveryJobs());
    } catch (e) {
      setError({ thrown: e });
    }
  }, []);

  const loadRules = useCallback(async () => {
    setLoadingRules(true);
    try {
      setPolicyClasses(await getPolicyClasses(configVersion));
    } catch (e) {
      setError({ thrown: e });
    } finally {
      setLoadingRules(false);
    }
  }, [configVersion]);

  useEffect(() => {
    if (enabled) {
      loadJobs();
      loadRules();
    }
  }, [enabled, loadJobs, loadRules]);

  // Poll the job list while any rules job is still running (simpler than the
  // onDiscoveryJobStatusChange subscription for a sample; the subscription is
  // the production-grade alternative). Reload rules when a job completes.
  useEffect(() => {
    const anyRunning = jobs.some(
      (j) => !TERMINAL_OK.has(j.status) && !TERMINAL_BAD.has(j.status),
    );
    if (anyRunning && !pollRef.current) {
      pollRef.current = setInterval(() => {
        loadJobs();
      }, 5000);
    } else if (!anyRunning && pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
      loadRules();
    }
    return () => {
      if (pollRef.current) {
        clearInterval(pollRef.current);
        pollRef.current = null;
      }
    };
  }, [jobs, loadJobs, loadRules]);

  const startDiscovery = useCallback(async () => {
    if (files.length === 0) return;
    if (!discoveryBucket) {
      setError({ message: messages.noBucket });
      return;
    }
    const file = files[0];
    setUploading(true);
    setError(null);
    try {
      setPhase(messages.phaseRequesting);
      const upload = await uploadDiscoveryDocument({
        fileName: file.name,
        contentType: file.type || 'application/pdf',
        bucket: discoveryBucket,
        version: configVersion,
      });
      if (upload.usePostMethod?.toLowerCase() !== 'true') {
        throw new WordedError(messages.unsupportedUpload);
      }
      setPhase(messages.phaseUploading);
      await uploadToS3(file, upload.presignedUrl);
      setPhase(messages.phaseStarted);
      setFiles([]);
      await loadJobs();
    } catch (e) {
      const msg = graphqlErrorMessage(e);
      // uploadDiscoveryDocument is Admin/Author only — surface a friendly hint.
      setError(
        /unauthor|not author|forbidden|access denied/i.test(msg)
          ? { message: messages.roleRequired }
          : { thrown: e },
      );
    } finally {
      setUploading(false);
      setPhase(null);
    }
  }, [files, discoveryBucket, configVersion, loadJobs]);

  return (
    <SpaceBetween size="l">
      {error && (
        <Alert type="error" dismissible onDismiss={() => setError(null)}>
          {'message' in error
            ? text.t(error.message)
            : error.thrown instanceof WordedError
              ? errorText(text, error.thrown)
              : graphqlErrorMessage(error.thrown)}
        </Alert>
      )}

      <Container
        header={
          <Header
            variant="h2"
            description={text.t(messages.discoveryIntro, { configVersion })}
          >
            {text.t(messages.discoveryTitle)}
          </Header>
        }
      >
        <SpaceBetween size="m">
          <FileUpload
            onChange={({ detail }) => setFiles(detail.value)}
            value={files}
            accept="application/pdf"
            i18nStrings={{
              uploadButtonText: () => text.t(messages.uploadButton),
              dropzoneText: () => text.t(messages.dropzone),
              removeFileAriaLabel: (i) => text.t(messages.removeFile, { position: i + 1 }),
              limitShowFewer: text.t(messages.showFewer),
              limitShowMore: text.t(messages.showMore),
              errorIconAriaLabel: text.t(messages.errorIcon),
            }}
            constraintText={text.t(messages.uploadConstraint)}
          />
          <Box>
            <Button
              variant="primary"
              onClick={startDiscovery}
              loading={uploading}
              disabled={!enabled || files.length === 0}
            >
              {text.t(messages.startDiscovery)}
            </Button>
            {phase !== null && (
              <Box display="inline-block" padding={{ left: 's' }}>
                <StatusIndicator type="in-progress">{text.t(phase)}</StatusIndicator>
              </Box>
            )}
          </Box>
        </SpaceBetween>
      </Container>

      <Table<DiscoveryJob>
        items={jobs}
        trackBy="jobId"
        columnDefinitions={[
          { id: 'documentKey', header: text.t(common.columnDocument), cell: (j) => j.documentKey || j.jobId },
          {
            id: 'status',
            header: text.t(common.columnStatus),
            cell: (j) => (
              <StatusIndicator type={jobIndicator(j.status)}>
                {j.statusMessage || j.status}
              </StatusIndicator>
            ),
          },
          {
            id: 'updatedAt',
            header: text.t(common.columnUpdated),
            cell: (j) =>
              j.updatedAt ? text.date(j.updatedAt) : '—',
          },
        ]}
        header={
          <Header
            counter={text.t(common.counter, { total: text.number(jobs.length) })}
            actions={<Button iconName="refresh" onClick={loadJobs} />}
          >
            {text.t(messages.jobsTitle)}
          </Header>
        }
        empty={<Box textAlign="center" padding="m">
            {text.t(messages.jobsEmpty)}
          </Box>}
      />

      <Container
        header={
          <Header
            variant="h2"
            counter={text.t(common.counter, { total: text.number(policyClasses.length) })}
            actions={
              <Button iconName="refresh" onClick={loadRules} loading={loadingRules}>
                {text.t(messages.rulesReload)}
              </Button>
            }
            description={text.t(messages.rulesDescription, { configVersion })}
          >
            {text.t(messages.rulesTitle)}
          </Header>
        }
      >
        {policyClasses.length === 0 ? (
          <Box textAlign="center" padding="m">
            {React.Children.toArray(
              text.rich(messages.rulesEmpty, {
                field: 'policy_classes',
                code: (chunks, key) => <code key={key}>{chunks}</code>,
              }),
            )}
          </Box>
        ) : (
          <SpaceBetween size="s">
            {policyClasses.map((pc) => (
              <ExpandableSection
                key={pc.policyType}
                headerText={text.t(messages.policyRules, {
                  policyType: pc.policyType,
                  count: pc.rules.length,
                })}
              >
                <SpaceBetween size="xs">
                  {pc.description && <Box variant="p">{pc.description}</Box>}
                  {pc.rules.map((r) => (
                    <Box key={r.name}>
                      <Box variant="awsui-key-label">{r.name}</Box>
                      <Box variant="p">{r.description || '—'}</Box>
                    </Box>
                  ))}
                </SpaceBetween>
              </ExpandableSection>
            ))}
          </SpaceBetween>
        )}
      </Container>
    </SpaceBetween>
  );
};

export default RulesDiscoveryView;
