// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Installs or updates an extension on a host deployed with CloudFormation.
 *
 * The same choices the Terraform dialog offers, as far as this host has them: open
 * the pre-filled stack in the CloudFormation console (which runs with the signed-in
 * user's own console permissions), or copy the `idp-feature-cli deploy` command
 * that does the same, with every value filled in by the host. Nothing here changes
 * the account; the console or the command does.
 *
 * Admin-only: FeaturePage opens it only for an Admin, and the server refuses the
 * launch URL to anyone else, which is the actual control.
 */

import React from 'react';
import { Box, Button, Container, Header, Modal, SpaceBetween } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import type { FeatureLaunchUrl } from '../../types/feature-platform';
import { CodeBlock } from './ExtensionTerraformModal';

/** What the dialog does: CloudFormation installs a new stack or updates the existing one. */
export type ExtensionCloudFormationAction = 'install' | 'update';

type NamedActionValues = { readonly action: ExtensionCloudFormationAction; readonly name: string };
type IntroValues = NamedActionValues & { readonly cli: 'yes' | 'no' };

const messages = defineMessages<{
  title: NamedActionValues;
  intro: IntroValues;
  consoleHeader: NoMessageValues;
  consoleDescription: NoMessageValues;
  consoleButton: { readonly action: ExtensionCloudFormationAction };
  cliHeader: NoMessageValues;
  cliDescription: NoMessageValues;
  copyCliCommand: NoMessageValues;
  close: NoMessageValues;
}>({
  title: {
    id: 'featurePage.cloudformation.title',
    defaultMessage: '{action, select, install {Install {name}} other {Update {name}}}',
    description:
      'Title of the dialog that installs or updates an extension on a host deployed with CloudFormation. {action} is install or update; {name} is the extension display name.',
  },
  intro: {
    id: 'featurePage.cloudformation.intro',
    defaultMessage:
      '{action, select, install {{name} is installed as a CloudFormation stack of its own.} other {{name} is updated by updating its CloudFormation stack.}} {cli, select, yes {Choose how: in the CloudFormation console, or with a command from a terminal. Either way, the extension} other {Do it in the CloudFormation console. The extension}} registers itself with this UI once its stack is deployed, typically within a few minutes.',
    description:
      'Introduction at the top of the CloudFormation install dialog. {action} is install or update; {name} is the extension display name; {cli} is yes when the dialog also shows a command for a terminal, and no when it offers the console only.',
  },
  consoleHeader: {
    id: 'featurePage.cloudformation.consoleHeader',
    defaultMessage: 'In the CloudFormation console',
    description: 'Header of the section of the CloudFormation install dialog that opens the stack in the AWS console.',
  },
  consoleDescription: {
    id: 'featurePage.cloudformation.consoleDescription',
    defaultMessage:
      'Opens the CloudFormation console in a new tab, with the template and its parameters filled in. Review them and confirm there. The console uses your own AWS permissions, which must allow creating everything the extension creates, IAM roles included.',
    description: 'Description of the console section of the CloudFormation install dialog.',
  },
  consoleButton: {
    id: 'featurePage.cloudformation.consoleButton',
    defaultMessage: '{action, select, install {Create the stack in the console} other {Update the stack in the console}}',
    description: 'Button of the CloudFormation install dialog that opens the console in a new tab. {action} is install or update.',
  },
  cliHeader: {
    id: 'featurePage.cloudformation.cliHeader',
    defaultMessage: 'From a terminal',
    description: 'Header of the section of the CloudFormation install dialog that shows the idp-feature-cli command.',
  },
  cliDescription: {
    id: 'featurePage.cloudformation.cliDescription',
    defaultMessage:
      'The same action with idp-feature-cli, with every value this host knows filled in. Run it with AWS credentials for this account that may create the extension, IAM roles included. If the extension template has a parameter with no default, add it with --parameters Name=value, or CloudFormation refuses to create the stack.',
    description:
      'Description of the command section of the CloudFormation install dialog. idp-feature-cli is the name of a command and --parameters Name=value is the option it takes; both stay as they are.',
  },
  copyCliCommand: {
    id: 'featurePage.cloudformation.copyCliCommand',
    defaultMessage: 'Copy the command',
    description: 'Accessible label of the Copy button beside the idp-feature-cli command in the CloudFormation install dialog.',
  },
  close: {
    id: 'featurePage.cloudformation.close',
    defaultMessage: 'Close',
    description: 'Button at the foot of the CloudFormation install dialog that closes it.',
  },
});

export interface ExtensionCloudFormationModalProps {
  featureDisplayName: string;
  action: ExtensionCloudFormationAction;
  /** What getFeatureLaunchUrl returned: the console link and the command. */
  launch: FeatureLaunchUrl;
  onDismiss: () => void;
}

const ExtensionCloudFormationModal = ({
  featureDisplayName,
  action,
  launch,
  onDismiss,
}: ExtensionCloudFormationModalProps): React.JSX.Element => {
  const intl = useIntl();
  const name = featureDisplayName;
  return (
    <Modal
      visible
      size="large"
      onDismiss={onDismiss}
      header={intl.formatMessage(messages.title, { action, name })}
      footer={
        <Box float="right">
          <Button onClick={onDismiss}>
            <FormattedMessage {...messages.close} />
          </Button>
        </Box>
      }
    >
      <SpaceBetween size="l">
        <Box>
          <FormattedMessage {...messages.intro} values={{ action, name, cli: launch.cliCommand ? 'yes' : 'no' }} />
        </Box>
        <Container
          data-testid="cloudformation-console"
          header={
            <Header variant="h3" description={intl.formatMessage(messages.consoleDescription)}>
              <FormattedMessage {...messages.consoleHeader} />
            </Header>
          }
        >
          <Button
            variant="primary"
            iconName="external"
            iconAlign="right"
            onClick={() => window.open(launch.launchUrl, '_blank', 'noopener,noreferrer')}
          >
            <FormattedMessage {...messages.consoleButton} values={{ action }} />
          </Button>
        </Container>
        {launch.cliCommand && (
          <CodeBlock
            testId="cloudformation-cli-command"
            header={<FormattedMessage {...messages.cliHeader} />}
            description={intl.formatMessage(messages.cliDescription)}
            text={launch.cliCommand}
            copyAriaLabel={intl.formatMessage(messages.copyCliCommand)}
          />
        )}
      </SpaceBetween>
    </Modal>
  );
};

export default ExtensionCloudFormationModal;
