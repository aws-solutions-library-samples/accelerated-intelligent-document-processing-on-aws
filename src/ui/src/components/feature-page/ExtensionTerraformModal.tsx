// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Installs, updates or uninstalls an extension on a host deployed with Terraform.
 *
 * On such a host there is no CloudFormation stack to send the admin to, so this
 * dialog shows the Terraform root configuration the host prepared for the action
 * (files, commands, the state-backend note and the `idp-feature-cli` equivalent),
 * which the admin applies from their own pipeline; reading it changes nothing in
 * the account. When the host's extension Terraform runner is on, a second tab
 * starts the same action in this account, behind a confirmation, and follows the
 * run's status and log until it finishes.
 *
 * Admin-only: FeaturePage opens it only for an Admin, and the server refuses the
 * operations to anyone else, which is the actual control.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Container,
  CopyToClipboard,
  FormField,
  Header,
  Input,
  KeyValuePairs,
  Modal,
  SpaceBetween,
  StatusIndicator,
  Tabs,
} from '@cloudscape-design/components';
import type { StatusIndicatorProps } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import { ConsoleLogger } from 'aws-amplify/utils';

import useExtensionTerraformConfiguration from '../../hooks/use-extension-terraform-configuration';
import useStartExtensionTerraformRun, { ExtensionTerraformRunConflictError } from '../../hooks/use-start-extension-terraform-run';
import useExtensionTerraformRun, { isTerminalRunStatus } from '../../hooks/use-extension-terraform-run';
import { useFormatters } from '../../i18n/format';
import type { ExtensionTerraformAction, ExtensionTerraformFile, ExtensionTerraformRun } from '../../types/feature-platform';
import { exportToTextFile } from '../common/download-func';
import { TerraformUnavailableReason } from './FeatureStateMessages';
import { getErrorMessage } from '../../utils/errorUtils';
import { UiError } from '../../hooks/utils/graphql-error';
import { terraformRunStatusIs } from '../../types/feature-platform';
import { colorBorderDividerDefault } from '@cloudscape-design/design-tokens';

const logger = new ConsoleLogger('ExtensionTerraformModal');

type ActionValues = { readonly action: ExtensionTerraformAction };
type NamedActionValues = { readonly action: ExtensionTerraformAction; readonly name: string };

const messages = defineMessages<{
  title: NamedActionValues;
  close: NoMessageValues;
  loading: NoMessageValues;
  loadError: NoMessageValues;
  retry: NoMessageValues;
  configTab: NoMessageValues;
  runTab: NoMessageValues;
  configIntro: NamedActionValues;
  runnerOff: NoMessageValues;
  detailsHeader: NoMessageValues;
  version: NoMessageValues;
  deploymentName: NoMessageValues;
  moduleSource: NoMessageValues;
  moduleSha256: NoMessageValues;
  filesHeader: NoMessageValues;
  filesDescription: NoMessageValues;
  noFiles: NoMessageValues;
  downloadAll: NoMessageValues;
  download: NoMessageValues;
  downloadFile: { readonly file: string };
  copy: NoMessageValues;
  copyFile: { readonly file: string };
  copied: NoMessageValues;
  copyFailed: NoMessageValues;
  commandsHeader: NoMessageValues;
  commandsDescription: NoMessageValues;
  copyCommands: NoMessageValues;
  backendHeader: NoMessageValues;
  cliHeader: NoMessageValues;
  cliDescription: NoMessageValues;
  copyCliCommand: NoMessageValues;
  actionName: ActionValues;
  actionLabel: NoMessageValues;
  extensionLabel: NoMessageValues;
  runIntro: NamedActionValues;
  startButton: ActionValues;
  confirmHeader: NamedActionValues;
  confirmApply: NoMessageValues;
  confirmDestroy: NoMessageValues;
  confirmTypeLabel: { readonly featureId: string };
  confirmTypeMismatch: NoMessageValues;
  confirmButton: ActionValues;
  cancel: NoMessageValues;
  conflictHeader: NoMessageValues;
  conflictBody: NoMessageValues;
  startError: NoMessageValues;
  statusLabel: NoMessageValues;
  status: { readonly status: string };
  startedBy: NoMessageValues;
  startedAt: NoMessageValues;
  finishedAt: NoMessageValues;
  runId: NoMessageValues;
  logHeader: NoMessageValues;
  logAriaLabel: NoMessageValues;
  logEmpty: NoMessageValues;
  readErrorHeader: NoMessageValues;
  readError: { readonly error: string };
  runningNote: NoMessageValues;
  succeeded: NamedActionValues;
  failedHeader: NoMessageValues;
  failedBody: NoMessageValues;
  startAnother: NoMessageValues;
}>({
  title: {
    id: 'featurePage.terraform.title',
    defaultMessage:
      '{action, select, install {Install {name} with Terraform} update {Update {name} with Terraform} other {Uninstall {name} with Terraform}}',
    description:
      'Title of the dialog that installs, updates or uninstalls an extension on a host deployed with Terraform. {action} is install, update or uninstall; {name} is the extension display name.',
  },
  close: {
    id: 'featurePage.terraform.close',
    defaultMessage: 'Close',
    description: 'Button at the foot of the extension Terraform dialog that closes it.',
  },
  loading: {
    id: 'featurePage.terraform.loading',
    defaultMessage: 'Loading the Terraform configuration',
    description: 'Shown in the extension Terraform dialog while the Terraform configuration is being read from the server.',
  },
  loadError: {
    id: 'featurePage.terraform.loadError',
    defaultMessage: 'Could not load the Terraform configuration',
    description: 'Header of the error shown in the extension Terraform dialog when the configuration could not be read.',
  },
  retry: {
    id: 'featurePage.terraform.retry',
    defaultMessage: 'Retry',
    description: 'Button of the error in the extension Terraform dialog: reads the Terraform configuration again.',
  },
  configTab: {
    id: 'featurePage.terraform.configTab',
    defaultMessage: 'Terraform configuration',
    description: 'Tab of the extension Terraform dialog that shows the Terraform files and commands to apply from your own pipeline.',
  },
  runTab: {
    id: 'featurePage.terraform.runTab',
    defaultMessage: 'Run in this account',
    description: 'Tab of the extension Terraform dialog that starts the action in this AWS account and follows its progress.',
  },
  configIntro: {
    id: 'featurePage.terraform.configIntro',
    defaultMessage:
      '{action, select, install {This host is deployed with Terraform, so {name} is installed as a Terraform module.} update {This host is deployed with Terraform, so {name} is updated as a Terraform module.} other {This host is deployed with Terraform, so {name} is uninstalled by destroying its Terraform module.}} Nothing on this tab changes your AWS account: apply the configuration below from your own Terraform pipeline.',
    description:
      'Introduction on the Terraform configuration tab of the extension Terraform dialog. {action} is install, update or uninstall; {name} is the extension display name.',
  },
  runnerOff: {
    id: 'featurePage.terraform.runnerOff',
    defaultMessage: 'The extension Terraform runner is off on this host, so the configuration can only be applied from your own pipeline.',
    description: 'Note on the Terraform configuration tab when the host cannot run Terraform itself.',
  },
  detailsHeader: {
    id: 'featurePage.terraform.detailsHeader',
    defaultMessage: 'Module',
    description: 'Header of the section that lists the published Terraform module of the extension (version, source and checksum).',
  },
  version: {
    id: 'featurePage.terraform.version',
    defaultMessage: 'Version',
    description: 'Label of the extension version in the extension Terraform dialog.',
  },
  deploymentName: {
    id: 'featurePage.terraform.deploymentName',
    defaultMessage: 'Deployment name',
    description: 'Label of the name the extension is deployed under on this host, such as idp-feature-my-extension.',
  },
  moduleSource: {
    id: 'featurePage.terraform.moduleSource',
    defaultMessage: 'Module source',
    description: 'Label of the URL the published Terraform module of the extension is downloaded from.',
  },
  moduleSha256: {
    id: 'featurePage.terraform.moduleSha256',
    defaultMessage: 'Module SHA-256',
    description: 'Label of the SHA-256 checksum the Terraform module is checked against.',
  },
  filesHeader: {
    id: 'featurePage.terraform.filesHeader',
    defaultMessage: 'Files',
    description: 'Header of the section that shows each file of the Terraform root configuration.',
  },
  filesDescription: {
    id: 'featurePage.terraform.filesDescription',
    defaultMessage: 'Save these files in a directory of their own: together they are the Terraform root configuration for this action.',
    description: 'Description under the Files header of the extension Terraform dialog.',
  },
  noFiles: {
    id: 'featurePage.terraform.noFiles',
    defaultMessage: 'The server returned no files for this action. Use the commands and the command-line equivalent below.',
    description: 'Empty state of the Files section of the extension Terraform dialog.',
  },
  downloadAll: {
    id: 'featurePage.terraform.downloadAll',
    defaultMessage: 'Download all files',
    description: 'Button that downloads every file of the Terraform root configuration, one download per file.',
  },
  download: {
    id: 'featurePage.terraform.download',
    defaultMessage: 'Download',
    description: 'Button beside one Terraform file that downloads it.',
  },
  downloadFile: {
    id: 'featurePage.terraform.downloadFile',
    defaultMessage: 'Download {file}',
    description: 'Accessible label of the Download button beside one Terraform file. {file} is the file name, such as main.tf.',
  },
  copy: {
    id: 'featurePage.terraform.copy',
    defaultMessage: 'Copy',
    description: 'Button that copies a Terraform file or a command to the clipboard.',
  },
  copyFile: {
    id: 'featurePage.terraform.copyFile',
    defaultMessage: 'Copy {file}',
    description: 'Accessible label of the Copy button beside one Terraform file. {file} is the file name, such as main.tf.',
  },
  copied: {
    id: 'featurePage.terraform.copied',
    defaultMessage: 'Copied',
    description: 'Confirmation shown after a Terraform file or command was copied to the clipboard.',
  },
  copyFailed: {
    id: 'featurePage.terraform.copyFailed',
    defaultMessage: 'Could not copy',
    description: 'Shown when the browser refused to copy a Terraform file or command to the clipboard.',
  },
  commandsHeader: {
    id: 'featurePage.terraform.commandsHeader',
    defaultMessage: 'Commands',
    description: 'Header of the section that shows the Terraform commands to run.',
  },
  commandsDescription: {
    id: 'featurePage.terraform.commandsDescription',
    defaultMessage: 'Run these in the directory that holds the files.',
    description: 'Description under the Commands header of the extension Terraform dialog.',
  },
  copyCommands: {
    id: 'featurePage.terraform.copyCommands',
    defaultMessage: 'Copy the commands',
    description: 'Accessible label of the Copy button beside the Terraform commands.',
  },
  backendHeader: {
    id: 'featurePage.terraform.backendHeader',
    defaultMessage: 'Terraform state',
    description: 'Header of the note that says where Terraform keeps the state of this extension. The note itself comes from the server.',
  },
  cliHeader: {
    id: 'featurePage.terraform.cliHeader',
    defaultMessage: 'Command-line equivalent',
    description: 'Header of the section that shows the same action as one idp-feature-cli command.',
  },
  cliDescription: {
    id: 'featurePage.terraform.cliDescription',
    defaultMessage: 'The same action from a terminal, with idp-feature-cli, which writes these files and runs Terraform for you.',
    description: 'Description under the Command-line equivalent header. idp-feature-cli is the name of a command and stays as it is.',
  },
  copyCliCommand: {
    id: 'featurePage.terraform.copyCliCommand',
    defaultMessage: 'Copy the command',
    description: 'Accessible label of the Copy button beside the idp-feature-cli command.',
  },
  actionName: {
    id: 'featurePage.terraform.actionName',
    defaultMessage: '{action, select, install {Install} update {Update} other {Uninstall}}',
    description: 'Value of the Action field in the extension Terraform dialog. {action} is install, update or uninstall.',
  },
  actionLabel: {
    id: 'featurePage.terraform.actionLabel',
    defaultMessage: 'Action',
    description: 'Label of the field that says whether the run installs, updates or uninstalls the extension.',
  },
  extensionLabel: {
    id: 'featurePage.terraform.extensionLabel',
    defaultMessage: 'Extension',
    description: 'Label of the field that names the extension the run acts on.',
  },
  runIntro: {
    id: 'featurePage.terraform.runIntro',
    defaultMessage:
      '{action, select, install {Install {name} from here: this host runs Terraform with the configuration on the other tab.} update {Update {name} from here: this host runs Terraform with the configuration on the other tab.} other {Uninstall {name} from here: this host runs Terraform with the configuration on the other tab.}}',
    description:
      'Introduction on the Run in this account tab, before a run starts. {action} is install, update or uninstall; {name} is the extension display name.',
  },
  startButton: {
    id: 'featurePage.terraform.startButton',
    defaultMessage:
      '{action, select, install {Install in this account} update {Update in this account} other {Uninstall from this account}}',
    description:
      'Button that asks to start the action in this AWS account; a confirmation follows. {action} is install, update or uninstall.',
  },
  confirmHeader: {
    id: 'featurePage.terraform.confirmHeader',
    defaultMessage:
      '{action, select, install {Install {name} in this account?} update {Update {name} in this account?} other {Uninstall {name} from this account?}}',
    description:
      'Header of the confirmation before a run starts. {action} is install, update or uninstall; {name} is the extension display name.',
  },
  confirmApply: {
    id: 'featurePage.terraform.confirmApply',
    defaultMessage: 'Starting the run applies changes to resources in this AWS account.',
    description: 'Body of the confirmation before an install or update run starts.',
  },
  confirmDestroy: {
    id: 'featurePage.terraform.confirmDestroy',
    defaultMessage:
      'Starting the run destroys the resources of this extension in this AWS account, and anything stored in them may be lost. This cannot be undone.',
    description: 'Body of the confirmation before an uninstall run starts.',
  },
  confirmTypeLabel: {
    id: 'featurePage.terraform.confirmTypeLabel',
    defaultMessage: 'To confirm, type the extension ID, {featureId}.',
    description:
      'Label of the field in which the admin types the extension ID to confirm an uninstall. {featureId} is the ID, such as my-extension.',
  },
  confirmTypeMismatch: {
    id: 'featurePage.terraform.confirmTypeMismatch',
    defaultMessage: 'The text does not match the extension ID.',
    description: 'Error under the uninstall confirmation field when what was typed is not the extension ID.',
  },
  confirmButton: {
    id: 'featurePage.terraform.confirmButton',
    defaultMessage: '{action, select, install {Start the installation} update {Start the update} other {Uninstall}}',
    description: 'Button of the confirmation that starts the run. {action} is install, update or uninstall.',
  },
  cancel: {
    id: 'featurePage.terraform.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the confirmation that goes back without starting a run.',
  },
  conflictHeader: {
    id: 'featurePage.terraform.conflictHeader',
    defaultMessage: 'A run is already in progress',
    description: 'Header shown when a run could not start because another run for the extension had not finished.',
  },
  conflictBody: {
    id: 'featurePage.terraform.conflictBody',
    defaultMessage: 'No new run was started, because another run for this extension has not finished. Its progress is shown below.',
    description: 'Body shown when a run could not start because another run for the extension had not finished.',
  },
  startError: {
    id: 'featurePage.terraform.startError',
    defaultMessage: 'Could not start the run',
    description: 'Header of the error shown when the server refused to start a run. The server message follows.',
  },
  statusLabel: {
    id: 'featurePage.terraform.statusLabel',
    defaultMessage: 'Status',
    description: 'Label of the status of a run.',
  },
  status: {
    id: 'featurePage.terraform.status',
    defaultMessage: '{status, select, PENDING {Pending} RUNNING {Running} SUCCEEDED {Succeeded} FAILED {Failed} other {{status}}}',
    description:
      'Status of a run of the extension Terraform runner. {status} is PENDING, RUNNING, SUCCEEDED or FAILED; any other value is shown as it is.',
  },
  startedBy: {
    id: 'featurePage.terraform.startedBy',
    defaultMessage: 'Started by',
    description: 'Label of the user who started a run.',
  },
  startedAt: {
    id: 'featurePage.terraform.startedAt',
    defaultMessage: 'Started',
    description: 'Label of the date and time a run started.',
  },
  finishedAt: {
    id: 'featurePage.terraform.finishedAt',
    defaultMessage: 'Finished',
    description: 'Label of the date and time a run finished.',
  },
  runId: {
    id: 'featurePage.terraform.runId',
    defaultMessage: 'Run ID',
    description: 'Label of the identifier of a run.',
  },
  logHeader: {
    id: 'featurePage.terraform.logHeader',
    defaultMessage: 'Log',
    description: 'Header of the box that shows the output of a run as it arrives.',
  },
  logAriaLabel: {
    id: 'featurePage.terraform.logAriaLabel',
    defaultMessage: 'Run log',
    description: 'Accessible label of the box that shows the output of a run.',
  },
  logEmpty: {
    id: 'featurePage.terraform.logEmpty',
    defaultMessage: 'No log output yet.',
    description: 'Shown in the run log box before the run has written anything.',
  },
  readErrorHeader: {
    id: 'featurePage.terraform.readErrorHeader',
    defaultMessage: 'Progress not updated',
    description: 'Header of the warning shown when the progress of a run could not be read.',
  },
  readError: {
    id: 'featurePage.terraform.readError',
    defaultMessage: 'Could not read the progress of the run: {error}. Trying again.',
    description:
      'Warning shown when the progress of a run could not be read; reading carries on. {error} is the text the server sent, shown as it is.',
  },
  runningNote: {
    id: 'featurePage.terraform.runningNote',
    defaultMessage: 'Closing this window does not stop the run. Open it again to follow the run.',
    description: 'Note under a run that has not finished.',
  },
  succeeded: {
    id: 'featurePage.terraform.succeeded',
    defaultMessage:
      '{action, select, install {{name} is installed.} update {{name} is updated.} other {{name} is uninstalled.}} The list of extensions has been refreshed.',
    description: 'Shown when a run succeeded. {action} is install, update or uninstall; {name} is the extension display name.',
  },
  failedHeader: {
    id: 'featurePage.terraform.failedHeader',
    defaultMessage: 'The run failed',
    description: 'Header of the error shown when a run failed.',
  },
  failedBody: {
    id: 'featurePage.terraform.failedBody',
    defaultMessage: 'The log above gives the reason. You can also apply the configuration from your own pipeline.',
    description: 'Body of the error shown when a run failed.',
  },
  startAnother: {
    id: 'featurePage.terraform.startAnother',
    defaultMessage: 'Start another run',
    description: 'Button shown after a run finished: goes back to the confirmation to start a new run.',
  },
});

/** The Cloudscape status indicator for each run status. */
const STATUS_INDICATOR: Record<string, StatusIndicatorProps.Type> = {
  PENDING: 'pending',
  RUNNING: 'in-progress',
  SUCCEEDED: 'success',
  FAILED: 'error',
};

const KNOWN_ACTIONS: readonly ExtensionTerraformAction[] = ['install', 'update', 'uninstall'];
const asAction = (value: string | null | undefined, fallback: ExtensionTerraformAction): ExtensionTerraformAction =>
  KNOWN_ACTIONS.includes(value as ExtensionTerraformAction) ? (value as ExtensionTerraformAction) : fallback;

const CODE_STYLE: React.CSSProperties = {
  margin: 0,
  maxHeight: '320px',
  overflow: 'auto',
  whiteSpace: 'pre',
  fontFamily: 'monospace',
  fontSize: '12px',
};

const LOG_STYLE: React.CSSProperties = {
  margin: 0,
  height: '280px',
  overflowY: 'auto',
  whiteSpace: 'pre-wrap',
  wordBreak: 'break-word',
  fontFamily: 'monospace',
  fontSize: '12px',
  padding: '8px',
  border: `1px solid ${colorBorderDividerDefault}`,
  borderRadius: '8px',
};

/** `main.tf` -> (`main`, `tf`); a name without a dot is downloaded as text. */
const splitFileName = (name: string): [string, string] => {
  const dot = name.lastIndexOf('.');
  return dot > 0 ? [name.slice(0, dot), name.slice(dot + 1)] : [name, 'txt'];
};

const downloadFile = (file: ExtensionTerraformFile): void => {
  const [base, extension] = splitFileName(file.name);
  void exportToTextFile(file.content, base, extension);
};

/** A block of code or commands with a Copy button. */
export const CodeBlock = ({
  header,
  description,
  text,
  copyAriaLabel,
  actions,
  testId,
}: {
  header: React.ReactNode;
  description?: React.ReactNode;
  text: string;
  copyAriaLabel: string;
  actions?: React.ReactNode;
  testId?: string;
}): React.JSX.Element => {
  const intl = useIntl();
  return (
    <Container
      data-testid={testId}
      header={
        <Header
          variant="h3"
          description={description}
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              {actions}
              <CopyToClipboard
                variant="button"
                textToCopy={text}
                copyButtonText={intl.formatMessage(messages.copy)}
                copyButtonAriaLabel={copyAriaLabel}
                copySuccessText={intl.formatMessage(messages.copied)}
                copyErrorText={intl.formatMessage(messages.copyFailed)}
              />
            </SpaceBetween>
          }
        >
          {header}
        </Header>
      }
    >
      <pre style={CODE_STYLE}>{text}</pre>
    </Container>
  );
};

export interface ExtensionTerraformModalProps {
  featureId: string;
  featureDisplayName: string;
  action: ExtensionTerraformAction;
  onDismiss: () => void;
  /** Called once when a run SUCCEEDS, so the page can read the installed extensions again. */
  onSucceeded: () => void;
  /** Poll interval of a run that has not finished; tests shorten it. */
  pollIntervalMs?: number;
}

const ExtensionTerraformModal = ({
  featureId,
  featureDisplayName,
  action,
  onDismiss,
  onSucceeded,
  pollIntervalMs,
}: ExtensionTerraformModalProps): React.JSX.Element => {
  // 1. Hooks
  const intl = useIntl();
  const { formatDateTime } = useFormatters();
  const { configuration, loading, error, refresh } = useExtensionTerraformConfiguration(featureId, action);
  const { start, loading: starting, error: startError } = useStartExtensionTerraformRun();
  const { run, logLines, polling, error: readError, attach, detach } = useExtensionTerraformRun(featureId, { pollIntervalMs });
  const [activeTabId, setActiveTabId] = useState<string>('configuration');
  const [confirming, setConfirming] = useState(false);
  const [typedId, setTypedId] = useState('');
  const [conflict, setConflict] = useState(false);
  const logRef = useRef<HTMLDivElement | null>(null);
  const reportedSuccessFor = useRef<string | null>(null);
  const attachedToActiveRun = useRef(false);

  // 2. Effects
  // A run already in progress when the dialog opens: follow it instead of offering Start.
  useEffect(() => {
    if (!configuration || attachedToActiveRun.current) return;
    attachedToActiveRun.current = true;
    if (configuration.runnerEnabled && configuration.activeRun) {
      attach(configuration.activeRun.runId, configuration.activeRun);
      setActiveTabId('run');
    }
  }, [configuration, attach]);

  // Follow the tail of the log.
  useEffect(() => {
    const box = logRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [logLines.length]);

  // Refresh the installed extensions once per successful run.
  useEffect(() => {
    if (run && terraformRunStatusIs(run.status, 'SUCCEEDED') && reportedSuccessFor.current !== run.runId) {
      reportedSuccessFor.current = run.runId;
      onSucceeded();
    }
  }, [run?.status, run?.runId, onSucceeded]);

  // 3. Memos
  const runAction = asAction(run?.action, action);
  const name = featureDisplayName;
  const uninstalling = action === 'uninstall';
  const confirmReady = !uninstalling || typedId.trim() === featureId;
  const runFinished = isTerminalRunStatus(run?.status);
  const files = useMemo(() => configuration?.files ?? [], [configuration]);

  // 4. Handlers
  const handleStart = useCallback(async () => {
    setConflict(false);
    try {
      const started: ExtensionTerraformRun = await start(featureId, action);
      setConfirming(false);
      setTypedId('');
      attach(started.runId, started);
    } catch (e) {
      if (e instanceof ExtensionTerraformRunConflictError) {
        setConflict(true);
        setConfirming(false);
        setTypedId('');
        // The extension's latest run is the one in progress.
        attach(null);
      } else {
        logger.debug('start refused; the hook holds the message', e);
      }
    }
  }, [start, featureId, action, attach]);

  const handleStartAnother = useCallback(() => {
    setConflict(false);
    detach();
    setConfirming(true);
  }, [detach]);

  const handleDownloadAll = useCallback(() => {
    files.forEach(downloadFile);
  }, [files]);

  // 5. Render
  const renderConfigurationTab = (): React.JSX.Element | null => {
    if (!configuration) return null;
    return (
      <SpaceBetween size="l">
        <Box variant="p">
          <FormattedMessage {...messages.configIntro} values={{ action, name }} />
        </Box>
        {!configuration.runnerEnabled && (
          <Alert type="info">
            <FormattedMessage {...messages.runnerOff} />
          </Alert>
        )}
        <Container header={<Header variant="h3">{intl.formatMessage(messages.detailsHeader)}</Header>}>
          <KeyValuePairs
            columns={2}
            items={[
              { label: intl.formatMessage(messages.version), value: configuration.version || '—' },
              { label: intl.formatMessage(messages.deploymentName), value: configuration.stackName || '—' },
              { label: intl.formatMessage(messages.moduleSource), value: configuration.moduleUrl || '—' },
              {
                label: intl.formatMessage(messages.moduleSha256),
                value: <Box variant="code">{configuration.moduleSha256 || '—'}</Box>,
              },
            ]}
          />
        </Container>
        <SpaceBetween size="s">
          <Header
            variant="h2"
            description={intl.formatMessage(messages.filesDescription)}
            actions={
              files.length > 0 && (
                <Button iconName="download" onClick={handleDownloadAll}>
                  <FormattedMessage {...messages.downloadAll} />
                </Button>
              )
            }
          >
            <FormattedMessage {...messages.filesHeader} />
          </Header>
          {files.length === 0 ? (
            <Box color="text-body-secondary">
              <FormattedMessage {...messages.noFiles} />
            </Box>
          ) : (
            files.map((file) => (
              <CodeBlock
                key={file.name}
                testId={`terraform-file-${file.name}`}
                header={<Box variant="code">{file.name}</Box>}
                text={file.content}
                copyAriaLabel={intl.formatMessage(messages.copyFile, { file: file.name })}
                actions={
                  <Button
                    iconName="download"
                    ariaLabel={intl.formatMessage(messages.downloadFile, { file: file.name })}
                    onClick={() => downloadFile(file)}
                  >
                    <FormattedMessage {...messages.download} />
                  </Button>
                }
              />
            ))
          )}
        </SpaceBetween>
        <CodeBlock
          testId="terraform-commands"
          header={<FormattedMessage {...messages.commandsHeader} />}
          description={intl.formatMessage(messages.commandsDescription)}
          text={configuration.commands}
          copyAriaLabel={intl.formatMessage(messages.copyCommands)}
        />
        {configuration.backendNote && (
          <Alert type="info" header={intl.formatMessage(messages.backendHeader)}>
            {configuration.backendNote}
          </Alert>
        )}
        <CodeBlock
          testId="terraform-cli-command"
          header={<FormattedMessage {...messages.cliHeader} />}
          description={intl.formatMessage(messages.cliDescription)}
          text={configuration.cliCommand}
          copyAriaLabel={intl.formatMessage(messages.copyCliCommand)}
        />
      </SpaceBetween>
    );
  };

  const renderConfirmation = (): React.JSX.Element => (
    <Alert
      type={uninstalling ? 'error' : 'warning'}
      header={intl.formatMessage(messages.confirmHeader, { action, name })}
      data-testid="terraform-run-confirmation"
    >
      <SpaceBetween size="m">
        <KeyValuePairs
          columns={3}
          items={[
            { label: intl.formatMessage(messages.actionLabel), value: intl.formatMessage(messages.actionName, { action }) },
            { label: intl.formatMessage(messages.extensionLabel), value: name },
            { label: intl.formatMessage(messages.version), value: configuration?.version || '—' },
          ]}
        />
        <Box variant="p">
          <FormattedMessage {...(uninstalling ? messages.confirmDestroy : messages.confirmApply)} />
        </Box>
        {uninstalling && (
          <FormField
            label={intl.formatMessage(messages.confirmTypeLabel, { featureId })}
            errorText={typedId.trim() && !confirmReady ? intl.formatMessage(messages.confirmTypeMismatch) : undefined}
          >
            <Input value={typedId} onChange={({ detail }) => setTypedId(detail.value)} />
          </FormField>
        )}
        <SpaceBetween direction="horizontal" size="xs">
          <Button
            variant="primary"
            disabled={!confirmReady}
            loading={starting}
            onClick={() => {
              void handleStart();
            }}
          >
            <FormattedMessage {...messages.confirmButton} values={{ action }} />
          </Button>
          <Button
            variant="link"
            onClick={() => {
              setConfirming(false);
              setTypedId('');
            }}
          >
            <FormattedMessage {...messages.cancel} />
          </Button>
        </SpaceBetween>
      </SpaceBetween>
    </Alert>
  );

  const renderRun = (current: ExtensionTerraformRun | null): React.JSX.Element => (
    <SpaceBetween size="m">
      <KeyValuePairs
        columns={3}
        items={[
          {
            label: intl.formatMessage(messages.statusLabel),
            value: current ? (
              <StatusIndicator type={STATUS_INDICATOR[current.status] ?? 'info'}>
                {intl.formatMessage(messages.status, { status: current.status })}
              </StatusIndicator>
            ) : (
              <StatusIndicator type="loading">{intl.formatMessage(messages.status, { status: 'PENDING' })}</StatusIndicator>
            ),
          },
          { label: intl.formatMessage(messages.actionLabel), value: intl.formatMessage(messages.actionName, { action: runAction }) },
          { label: intl.formatMessage(messages.version), value: current?.version || '—' },
          { label: intl.formatMessage(messages.startedBy), value: current?.startedBy || '—' },
          {
            label: intl.formatMessage(messages.startedAt),
            value: current?.startedAt ? formatDateTime(new Date(current.startedAt)) : '—',
          },
          {
            label: intl.formatMessage(messages.finishedAt),
            value: current?.finishedAt ? formatDateTime(new Date(current.finishedAt)) : '—',
          },
          { label: intl.formatMessage(messages.runId), value: <Box variant="code">{current?.runId || '—'}</Box> },
        ]}
      />
      {current?.message && <Box variant="p">{current.message}</Box>}
      {readError && (
        <Alert type="warning" header={intl.formatMessage(messages.readErrorHeader)}>
          <FormattedMessage {...messages.readError} values={{ error: getErrorMessage(readError, intl) }} />
        </Alert>
      )}
      <SpaceBetween size="xs">
        <Header variant="h3">
          <FormattedMessage {...messages.logHeader} />
        </Header>
        <div
          ref={logRef}
          role="log"
          aria-live="polite"
          aria-label={intl.formatMessage(messages.logAriaLabel)}
          data-testid="terraform-run-log"
          style={LOG_STYLE}
        >
          {logLines.length === 0 ? (
            <Box color="text-body-secondary">
              <FormattedMessage {...messages.logEmpty} />
            </Box>
          ) : (
            logLines.join('\n')
          )}
        </div>
      </SpaceBetween>
      {polling && (
        <Box color="text-body-secondary">
          <FormattedMessage {...messages.runningNote} />
        </Box>
      )}
      {runFinished && terraformRunStatusIs(current?.status, 'SUCCEEDED') && (
        <Alert type="success">
          <FormattedMessage {...messages.succeeded} values={{ action: runAction, name }} />
        </Alert>
      )}
      {runFinished && terraformRunStatusIs(current?.status, 'FAILED') && (
        <Alert type="error" header={intl.formatMessage(messages.failedHeader)}>
          <FormattedMessage {...messages.failedBody} />
        </Alert>
      )}
      {runFinished && (
        <Box>
          <Button onClick={handleStartAnother}>
            <FormattedMessage {...messages.startAnother} />
          </Button>
        </Box>
      )}
    </SpaceBetween>
  );

  const attached = polling || run !== null;

  const renderRunTab = (): React.JSX.Element => (
    <SpaceBetween size="l">
      {conflict && (
        <Alert type="info" header={intl.formatMessage(messages.conflictHeader)}>
          <FormattedMessage {...messages.conflictBody} />
        </Alert>
      )}
      {startError && !attached && (
        <Alert type="error" header={intl.formatMessage(messages.startError)}>
          {getErrorMessage(startError, intl)}
        </Alert>
      )}
      {attached ? (
        renderRun(run)
      ) : confirming ? (
        renderConfirmation()
      ) : (
        <SpaceBetween size="m">
          <Box variant="p">
            <FormattedMessage {...messages.runIntro} values={{ action, name }} />
          </Box>
          <Box>
            <Button variant="primary" onClick={() => setConfirming(true)}>
              <FormattedMessage {...messages.startButton} values={{ action }} />
            </Button>
          </Box>
        </SpaceBetween>
      )}
    </SpaceBetween>
  );

  let body: React.ReactNode;
  if (loading && !configuration) {
    body = (
      <Box textAlign="center" padding="xl">
        <StatusIndicator type="loading">
          <FormattedMessage {...messages.loading} />
        </StatusIndicator>
      </Box>
    );
  } else if (error || !configuration) {
    body = (
      <Alert
        type="error"
        header={intl.formatMessage(messages.loadError)}
        action={
          <Button onClick={() => void refresh()}>
            <FormattedMessage {...messages.retry} />
          </Button>
        }
      >
        {/* The server's reason a release cannot be installed here reads in the UI's language. */}
        {/* The reason is matched against the server's English, so it is passed as sent; an error the UI raised is worded. */}
        {error?.message ? <TerraformUnavailableReason reason={error instanceof UiError ? error.wordedWith(intl) : error.message} /> : null}
      </Alert>
    );
  } else {
    const tabs = [
      { id: 'configuration', label: intl.formatMessage(messages.configTab), content: renderConfigurationTab() },
      ...(configuration.runnerEnabled ? [{ id: 'run', label: intl.formatMessage(messages.runTab), content: renderRunTab() }] : []),
    ];
    body = <Tabs tabs={tabs} activeTabId={activeTabId} onChange={({ detail }) => setActiveTabId(detail.activeTabId)} />;
  }

  return (
    <Modal
      visible
      size="large"
      onDismiss={onDismiss}
      header={intl.formatMessage(messages.title, { action, name })}
      footer={
        <Box float="right">
          <Button variant="link" onClick={onDismiss}>
            <FormattedMessage {...messages.close} />
          </Button>
        </Box>
      }
    >
      {body}
    </Modal>
  );
};

export default ExtensionTerraformModal;

const buttonMessages = defineMessages<{ uninstall: NoMessageValues }>({
  uninstall: {
    id: 'featurePage.terraform.uninstall',
    defaultMessage: 'Uninstall',
    description:
      'Button on the page of an extension installed with Terraform, for Admin users only: opens the dialog that uninstalls the extension.',
  },
});

/** The Uninstall action of an extension installed with Terraform (Admin only; FeaturePage decides). */
export const UninstallExtensionButton = ({ onClick }: { onClick: () => void }): React.JSX.Element => (
  <Box>
    <Button iconName="remove" onClick={onClick} data-testid="extension-uninstall">
      <FormattedMessage {...buttonMessages.uninstall} />
    </Button>
  </Box>
);
