// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Admin's content of the "Update available" popover: the version summary, then the
 * link to the AWS CloudFormation console's Update-stack page for the new template.
 *
 * A console update runs none of the CLI's checks and applies no extension again. An
 * extension that reads the host's values (bucket names, the user pool and its client,
 * ...) is affected either way: one in Parameter Store mode resolved them when its own
 * stack was deployed and keeps the old value of anything the update changes until it is
 * applied again, and one that imports the main stack's exports makes CloudFormation
 * refuse an update that changes a value it imports.
 *
 * So every installed extension that names host values is listed, whatever its recorded
 * `hostValueSource` says: that field comes from the stack parameters the registration
 * recorded, and the registration is not rewritten when an extension is later switched to
 * Parameter Store (`idp-cli upgrade reapply-extensions --host-value-source ssm`), so an
 * extension in Parameter Store mode can still be recorded as `exports`.
 *
 * When the installed extensions could not be read at all, whether the update affects any
 * is not known, and this says so instead of offering the link as if there were none.
 *
 * In both cases the console link is held behind an acknowledgement, the UI's equivalent
 * of the CLI's `--allow-stale-extensions`. With no such extension, it renders what it
 * always did.
 */

import React, { useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { Alert, Box, Checkbox, CopyToClipboard, Link, SpaceBetween, StatusIndicator } from '@cloudscape-design/components';
import type { InstalledFeature } from '../../types/feature-platform';

const messages = defineMessages<{
  updateStackLink: NoMessageValues;
  updateStackHelp: NoMessageValues;
  staleHeader: NoMessageValues;
  staleBody: { readonly count: number };
  staleItem: { readonly name: string; readonly values: string; readonly strong: MessageTag };
  checkCommandLabel: NoMessageValues;
  deployCommandLabel: NoMessageValues;
  reapplyCommandLabel: NoMessageValues;
  copyCommand: NoMessageValues;
  commandCopied: NoMessageValues;
  copyFailed: NoMessageValues;
  acknowledge: { readonly count: number; readonly names: string };
  unknownHeader: NoMessageValues;
  unknownBody: NoMessageValues;
  acknowledgeUnknown: NoMessageValues;
  checkingExtensions: NoMessageValues;
}>({
  updateStackLink: {
    id: 'navigation.deploymentInfo.updateStackLink',
    defaultMessage: 'Update stack in CloudFormation →',
    description:
      'Link in the Update available popover, for Admin users, that opens the AWS CloudFormation console on the stack update page (new tab).',
  },
  updateStackHelp: {
    id: 'navigation.deploymentInfo.updateStackHelp',
    defaultMessage: 'Opens the AWS CloudFormation console with the new template URL pre-filled. Review parameters before applying.',
    description: 'Small print under the CloudFormation link of the Update available popover, for Admin users.',
  },
  staleHeader: {
    id: 'navigation.updateStack.staleHeader',
    defaultMessage: 'Extensions that read host values',
    description:
      'Header of a warning in the Update available popover, for Admin users. Host values are values the IDP stack publishes for its installed extensions (bucket names, the user pool).',
  },
  staleBody: {
    id: 'navigation.updateStack.staleBody',
    defaultMessage:
      "An update made in the console does not apply {count, plural, one {this extension} other {these extensions}} again. An extension in Parameter Store mode keeps the old value of anything the update changes. One that imports the main stack's exports makes such an update fail.",
    description:
      'Text of the warning in the Update available popover. {count} is the number of installed extensions listed under it. "Parameter Store" is an AWS product name and stays as it is; "exports" are CloudFormation stack exports.',
  },
  staleItem: {
    id: 'navigation.updateStack.staleItem',
    defaultMessage: '<strong>{name}</strong>: {values}',
    description:
      'One item of the list in the warning of the Update available popover. {name} is the display name of an installed extension; {values} is the list of the host value names it reads, such as "UserPoolId and UserPoolClientId", whose names stay in English; <strong> puts the name in bold.',
  },
  checkCommandLabel: {
    id: 'navigation.updateStack.checkCommandLabel',
    defaultMessage: 'Names the extensions this update affects:',
    description: 'Label above a command line (idp-cli upgrade check) in the warning of the Update available popover.',
  },
  deployCommandLabel: {
    id: 'navigation.updateStack.deployCommandLabel',
    defaultMessage: 'Updates the stack and applies the extensions again:',
    description: 'Label above a command line (idp-cli deploy ... --wait) in the warning of the Update available popover.',
  },
  reapplyCommandLabel: {
    id: 'navigation.updateStack.reapplyCommandLabel',
    defaultMessage: 'After an update in the console, applies again the extensions that hold an old value:',
    description: 'Label above a command line (idp-cli upgrade reapply-extensions) in the warning of the Update available popover.',
  },
  copyCommand: {
    id: 'navigation.updateStack.copyCommand',
    defaultMessage: 'Copy command',
    description: 'Screen-reader label of the copy button next to a command line in the Update available popover.',
  },
  commandCopied: {
    id: 'navigation.updateStack.commandCopied',
    defaultMessage: 'Command copied',
    description: 'Confirmation shown after a command line of the Update available popover is copied to the clipboard.',
  },
  copyFailed: {
    id: 'navigation.updateStack.copyFailed',
    defaultMessage: 'Could not copy the command',
    description: 'Error shown when a command line of the Update available popover could not be copied to the clipboard.',
  },
  acknowledge: {
    id: 'navigation.updateStack.acknowledge',
    defaultMessage:
      'Update in the console anyway. {count, plural, one {{names} may keep old host values until it is applied again, or the update may fail.} other {{names} may keep old host values until they are applied again, or the update may fail.}}',
    description:
      'Checkbox in the Update available popover that shows the link to the CloudFormation console once ticked. {names} is the list of the display names of the extensions in the warning above, such as "Alpha and Beta"; {count} is how many there are.',
  },
  unknownHeader: {
    id: 'navigation.updateStack.unknownHeader',
    defaultMessage: 'Installed extensions could not be read',
    description:
      'Header of a warning in the Update available popover, for Admin users, when the list of installed extensions failed to load.',
  },
  unknownBody: {
    id: 'navigation.updateStack.unknownBody',
    defaultMessage: 'Whether this update affects any installed extension is not known. This command names the extensions it affects:',
    description:
      'Text of the warning in the Update available popover when the list of installed extensions failed to load. A command line follows it.',
  },
  acknowledgeUnknown: {
    id: 'navigation.updateStack.acknowledgeUnknown',
    defaultMessage: 'Update in the console anyway.',
    description:
      'Checkbox in the Update available popover, shown when the list of installed extensions failed to load, that shows the link to the CloudFormation console once ticked.',
  },
  checkingExtensions: {
    id: 'navigation.updateStack.checkingExtensions',
    defaultMessage: 'Checking installed extensions',
    description:
      'Loading indicator in the Update available popover, for Admin users, while the list of installed extensions is read; the link to the CloudFormation console appears once it is.',
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

/**
 * The installed extensions a console update of the host can leave behind: those that
 * name at least one host value. `hostValueSource` is deliberately not consulted (see the
 * module comment): an extension in either mode is affected, in different ways.
 */
export const hostValueExtensions = (features: readonly InstalledFeature[]): InstalledFeature[] =>
  features.filter((f) => (f.hostValues?.length ?? 0) > 0);

/**
 * A value as one shell word: as it is when it holds only characters no POSIX shell
 * treats specially (a stack name, an S3 template URL), otherwise single-quoted, so a
 * pasted command can never run more than the one command shown.
 */
export const shellWord = (value: string): string => (/^[A-Za-z0-9_./:@%+=,-]+$/.test(value) ? value : `'${value.replace(/'/g, `'\\''`)}'`);

export interface UpdateStackPopoverContentProps {
  /** The latest and the deployed version, rendered first. */
  versionSummary: React.ReactNode;
  /** The CloudFormation console's Update-stack link for the new template. */
  cfnUpdateStackUrl: string;
  stackName: string;
  templateUrl: string;
  /**
   * The deployed AWS Region, the one the console link names. Every command carries it as
   * `--region`, so a command run with another default Region still reaches this stack;
   * omitted from them when unknown.
   */
  region?: string;
  /** The installed extensions, from useInstalledFeatures. */
  features: readonly InstalledFeature[];
  /**
   * True while the installed extensions are still being read. The console link is held
   * back until they are, since an empty list then says nothing.
   */
  featuresLoading?: boolean;
  /**
   * True when the installed extensions could not be read (other than because this
   * deployment has no feature platform), so an empty list says nothing either.
   */
  featuresUnknown?: boolean;
}

/**
 * One idp-cli command line, copyable. It is given as its words, each a shell word
 * already: a command is never translated, so it is not a message.
 */
const Command = ({ argv }: { argv: readonly string[] }): React.JSX.Element => {
  const intl = useIntl();
  return (
    <div className="idp-update-command">
      <CopyToClipboard
        variant="inline"
        textToCopy={argv.join(' ')}
        copyButtonAriaLabel={intl.formatMessage(messages.copyCommand)}
        copySuccessText={intl.formatMessage(messages.commandCopied)}
        copyErrorText={intl.formatMessage(messages.copyFailed)}
      />
    </div>
  );
};

const UpdateStackPopoverContent = ({
  versionSummary,
  cfnUpdateStackUrl,
  stackName,
  templateUrl,
  region,
  features,
  featuresLoading = false,
  featuresUnknown = false,
}: UpdateStackPopoverContentProps): React.JSX.Element => {
  const intl = useIntl();
  const [acknowledged, setAcknowledged] = useState(false);
  const affected = featuresUnknown ? [] : hostValueExtensions(features);
  const needsAcknowledgement = featuresUnknown || affected.length > 0;
  const linkShown = !featuresLoading && (!needsAcknowledgement || acknowledged);
  const stack = shellWord(stackName);
  const template = shellWord(templateUrl);
  const regionArgs = region ? ['--region', shellWord(region)] : [];
  const checkCommand = ['idp-cli', 'upgrade', 'check', '--stack-name', stack, '--template-url', template, ...regionArgs];

  return (
    <SpaceBetween size="xs">
      {versionSummary}
      {featuresLoading && (
        <StatusIndicator type="loading">
          <FormattedMessage {...messages.checkingExtensions} />
        </StatusIndicator>
      )}
      {featuresUnknown && (
        <Alert type="warning" header={intl.formatMessage(messages.unknownHeader)}>
          <SpaceBetween size="xs">
            <Box variant="p">
              <FormattedMessage {...messages.unknownBody} />
            </Box>
            <Command argv={checkCommand} />
          </SpaceBetween>
        </Alert>
      )}
      {affected.length > 0 && (
        <Alert type="warning" header={intl.formatMessage(messages.staleHeader)}>
          <SpaceBetween size="xs">
            <Box variant="p">
              <FormattedMessage {...messages.staleBody} values={{ count: affected.length }} />
            </Box>
            <ul>
              {affected.map((f) => (
                <li key={f.featureId}>
                  <FormattedMessage
                    {...messages.staleItem}
                    values={{ name: f.displayName, values: intl.formatList(f.hostValues ?? []), strong }}
                  />
                </li>
              ))}
            </ul>
            <Box variant="small">
              <FormattedMessage {...messages.checkCommandLabel} />
            </Box>
            <Command argv={checkCommand} />
            <Box variant="small">
              <FormattedMessage {...messages.deployCommandLabel} />
            </Box>
            <Command argv={['idp-cli', 'deploy', '--stack-name', stack, '--template-url', template, ...regionArgs, '--wait']} />
            <Box variant="small">
              <FormattedMessage {...messages.reapplyCommandLabel} />
            </Box>
            <Command argv={['idp-cli', 'upgrade', 'reapply-extensions', '--stack-name', stack, ...regionArgs]} />
          </SpaceBetween>
        </Alert>
      )}
      {needsAcknowledgement && (
        <Checkbox checked={acknowledged} onChange={({ detail }) => setAcknowledged(detail.checked)}>
          {featuresUnknown
            ? intl.formatMessage(messages.acknowledgeUnknown)
            : intl.formatMessage(messages.acknowledge, {
                count: affected.length,
                names: intl.formatList(affected.map((f) => f.displayName)),
              })}
        </Checkbox>
      )}
      {linkShown && (
        <Link external href={cfnUpdateStackUrl}>
          <FormattedMessage {...messages.updateStackLink} />
        </Link>
      )}
      {linkShown && (
        <Box variant="small" color="text-body-secondary">
          <FormattedMessage {...messages.updateStackHelp} />
        </Box>
      )}
    </SpaceBetween>
  );
};

export default UpdateStackPopoverContent;
