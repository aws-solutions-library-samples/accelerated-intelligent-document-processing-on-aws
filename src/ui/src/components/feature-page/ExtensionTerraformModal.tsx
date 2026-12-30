// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Installs, updates or uninstalls an extension on a host deployed with Terraform.
 *
 * On such a host there is no CloudFormation stack to send the admin to, so this
 * dialog shows the Terraform root configuration the host prepared for the action
 * (files, commands, the state-backend note and the `idp-feature-cli` equivalent),
 * which the admin applies from their own pipeline or terminal; reading it changes
 * nothing in the account. The host does not run Terraform itself.
 *
 * Admin-only: FeaturePage opens it only for an Admin, and the server refuses the
 * operation to anyone else, which is the actual control.
 */

import React, { useCallback, useMemo } from 'react';
import {
  Alert,
  Box,
  Button,
  Container,
  CopyToClipboard,
  Header,
  KeyValuePairs,
  Modal,
  SpaceBetween,
  StatusIndicator,
} from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import useExtensionTerraformConfiguration from '../../hooks/use-extension-terraform-configuration';
import type { ExtensionTerraformAction, ExtensionTerraformFile } from '../../types/feature-platform';
import { exportToTextFile } from '../common/download-func';
import { TerraformUnavailableReason } from './FeatureStateMessages';
import { UiError } from '../../hooks/utils/graphql-error';

type NamedActionValues = { readonly action: ExtensionTerraformAction; readonly name: string };

const messages = defineMessages<{
  title: NamedActionValues;
  close: NoMessageValues;
  loading: NoMessageValues;
  loadError: NoMessageValues;
  retry: NoMessageValues;
  configIntro: NamedActionValues;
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
  configIntro: {
    id: 'featurePage.terraform.configIntro',
    defaultMessage:
      '{action, select, install {This host is deployed with Terraform, so {name} is installed as a Terraform module.} update {This host is deployed with Terraform, so {name} is updated as a Terraform module.} other {This host is deployed with Terraform, so {name} is uninstalled by destroying its Terraform module.}} Nothing in this dialog changes your AWS account: apply the configuration below from your own Terraform pipeline.',
    description:
      'Introduction at the top of the extension Terraform dialog. {action} is install, update or uninstall; {name} is the extension display name.',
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
});

const CODE_STYLE: React.CSSProperties = {
  margin: 0,
  maxHeight: '320px',
  overflow: 'auto',
  whiteSpace: 'pre',
  fontFamily: 'monospace',
  fontSize: '12px',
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
}

const ExtensionTerraformModal = ({ featureId, featureDisplayName, action, onDismiss }: ExtensionTerraformModalProps): React.JSX.Element => {
  // 1. Hooks
  const intl = useIntl();
  const { configuration, loading, error, refresh } = useExtensionTerraformConfiguration(featureId, action);

  // 2. Memos
  const name = featureDisplayName;
  const files = useMemo(() => configuration?.files ?? [], [configuration]);

  // 3. Handlers
  const handleDownloadAll = useCallback(() => {
    files.forEach(downloadFile);
  }, [files]);

  // 4. Render
  const renderConfiguration = (): React.JSX.Element | null => {
    if (!configuration) return null;
    return (
      <SpaceBetween size="l">
        <Box variant="p">
          <FormattedMessage {...messages.configIntro} values={{ action, name }} />
        </Box>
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
    body = renderConfiguration();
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
