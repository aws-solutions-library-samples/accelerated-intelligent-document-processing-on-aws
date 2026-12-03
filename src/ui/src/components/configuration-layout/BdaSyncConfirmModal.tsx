// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Syncing a configuration profile's document classes to BDA blueprints, and the dialog
 * that confirms it. Two places sync to BDA: activating a BDA profile on the
 * Configuration Profiles list, which syncs first and then activates, and Sync to BDA on
 * a profile's page, which asks which BDA project to sync to. Both confirm in this
 * dialog and send the request through `requestBdaSync`, so the two cannot drift.
 */

import React, { useEffect, useState } from 'react';
import { Alert, Box, Button, FormField, Input, Modal, RadioGroup, SpaceBetween } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { syncBdaIdp } from '../../graphql/generated';
import type { SyncBdaIdpMutation } from '../../graphql/generated/operation-types';

const client = generateClient();

/** The `bdaProjectArn` that asks the server to create a new BDA project for the profile. */
export const CREATE_NEW_BDA_PROJECT = 'CREATE_NEW';

/** Which way a sync runs: classes to blueprints, blueprints to classes, or both. */
export type BdaSyncDirection = 'idp_to_bda' | 'bda_to_idp' | 'bidirectional';

export interface BdaSyncRequest {
  versionName: string;
  direction: BdaSyncDirection;
  /** `replace` (remove what the other side lacks) or `merge`. */
  syncMode?: string;
  /** The project to sync with; the linked one when omitted. */
  bdaProjectArn?: string;
}

/** The server's answer to a sync. */
export type BdaSyncResult = NonNullable<SyncBdaIdpMutation['syncBdaIdp']>;

/** Sends one sync. The project ARN the server uses is always saved on the profile. */
export const requestBdaSync = async ({
  versionName,
  direction,
  syncMode = 'replace',
  bdaProjectArn,
}: BdaSyncRequest): Promise<BdaSyncResult | null> => {
  const variables: Record<string, unknown> = { versionName, direction, syncMode, saveArn: true };
  if (bdaProjectArn) variables.bdaProjectArn = bdaProjectArn;
  const result = await client.graphql({ query: syncBdaIdp, variables });
  return (result.data.syncBdaIdp as BdaSyncResult | null | undefined) ?? null;
};

const messages = defineMessages<{
  cancel: NoMessageValues;
  activateHeader: NoMessageValues;
  activateBody: { readonly profile: string; readonly strong: MessageTag };
  activateNoProfile: NoMessageValues;
  confirmActivate: NoMessageValues;
  syncHeader: NoMessageValues;
  syncBody: { readonly profile: string; readonly strong: MessageTag };
  projectLabel: NoMessageValues;
  projectDescription: NoMessageValues;
  linkedLabel: NoMessageValues;
  linkedDescription: { readonly arn: string };
  noLinkedProject: NoMessageValues;
  createLabel: NoMessageValues;
  createDescription: NoMessageValues;
  existingLabel: NoMessageValues;
  existingDescription: NoMessageValues;
  arnLabel: NoMessageValues;
  arnDescription: NoMessageValues;
  arnPlaceholder: NoMessageValues;
  arnInvalid: NoMessageValues;
  confirmSync: NoMessageValues;
}>({
  cancel: {
    id: 'configuration.bdaSync.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the BDA sync confirmation dialog without syncing or activating anything.',
  },
  activateHeader: {
    id: 'configuration.bdaSync.activateHeader',
    defaultMessage: 'Confirm Activate Profile',
    description: 'Header of the dialog that confirms activating a configuration profile in BDA mode, which first syncs it to BDA.',
  },
  activateBody: {
    id: 'configuration.bdaSync.activateBody',
    defaultMessage:
      'Activating version <strong>{profile}</strong> will first sync your IDP document classes to BDA blueprints, then set it as the active configuration profile.',
    description:
      'Warning in the dialog that confirms activating a configuration profile in BDA mode. {profile} is the profile name; <strong> marks it in bold.',
  },
  activateNoProfile: {
    id: 'configuration.bdaSync.activateNoProfile',
    defaultMessage: 'No version selected. Please select a version to activate.',
    description: 'Warning in the activation dialog when no configuration profile is chosen.',
  },
  confirmActivate: {
    id: 'configuration.bdaSync.confirmActivate',
    defaultMessage: 'Confirm Activate',
    description: 'Button that syncs the configuration profile to BDA and then activates it.',
  },
  syncHeader: {
    id: 'configuration.bdaSync.syncHeader',
    defaultMessage: 'Sync to BDA',
    description: "Header of the dialog that syncs a configuration profile's document classes to BDA blueprints.",
  },
  syncBody: {
    id: 'configuration.bdaSync.syncBody',
    defaultMessage: 'This will sync your IDP document classes as BDA blueprints for version <strong>{profile}</strong>.',
    description: 'Information in the Sync to BDA dialog. {profile} is the configuration profile name; <strong> marks it in bold.',
  },
  projectLabel: {
    id: 'configuration.bdaSync.projectLabel',
    defaultMessage: 'BDA Project',
    description: 'Label of the choice, in the Sync to BDA dialog, of which BDA project to sync to.',
  },
  projectDescription: {
    id: 'configuration.bdaSync.projectDescription',
    defaultMessage: 'Choose how to sync your configuration to BDA.',
    description: 'Hint under the BDA Project choice in the Sync to BDA dialog.',
  },
  linkedLabel: {
    id: 'configuration.bdaSync.linkedLabel',
    defaultMessage: 'Sync to linked project',
    description: 'Sync to BDA dialog: the option that updates the BDA project already linked to the profile.',
  },
  linkedDescription: {
    id: 'configuration.bdaSync.linkedDescription',
    defaultMessage: 'Update blueprints in the linked project: {arn}',
    description: 'Hint of the "Sync to linked project" option. {arn} is the ARN of the linked BDA project.',
  },
  noLinkedProject: {
    id: 'configuration.bdaSync.noLinkedProject',
    defaultMessage: 'No BDA project is linked to this version.',
    description: 'Hint of the disabled "Sync to linked project" option when the profile has no linked BDA project.',
  },
  createLabel: {
    id: 'configuration.bdaSync.createLabel',
    defaultMessage: 'Create a new BDA project',
    description: 'Sync to BDA dialog: the option that creates a new BDA project for the profile.',
  },
  createDescription: {
    id: 'configuration.bdaSync.createDescription',
    defaultMessage: 'A new BDA project will be automatically created for this configuration profile.',
    description: 'Hint of the "Create a new BDA project" option in the Sync to BDA dialog.',
  },
  existingLabel: {
    id: 'configuration.bdaSync.existingLabel',
    defaultMessage: 'Use a different BDA project',
    description: 'Sync to BDA dialog: the option that syncs to another existing BDA project, given by its ARN.',
  },
  existingDescription: {
    id: 'configuration.bdaSync.existingDescription',
    defaultMessage: 'Enter the ARN of an existing BDA project to sync to.',
    description: 'Hint of the "Use a different BDA project" option in the Sync to BDA dialog.',
  },
  arnLabel: {
    id: 'configuration.bdaSync.arnLabel',
    defaultMessage: 'BDA Project ARN',
    description: 'Label of the field, in the Sync to BDA dialog, for the ARN of the BDA project to sync to.',
  },
  arnDescription: {
    id: 'configuration.bdaSync.arnDescription',
    defaultMessage: 'Enter the ARN of the existing BDA Data Automation project.',
    description: 'Hint under the BDA Project ARN field in the Sync to BDA dialog.',
  },
  arnPlaceholder: {
    id: 'configuration.bdaSync.arnPlaceholder',
    defaultMessage: 'arn:aws:bedrock:us-east-1:123456789012:data-automation-project/...',
    description: 'Placeholder of the BDA Project ARN field: the shape of a BDA project ARN. Keep it as is.',
  },
  arnInvalid: {
    id: 'configuration.bdaSync.arnInvalid',
    defaultMessage: 'ARN must start with arn:aws',
    description: 'Error under the BDA Project ARN field when the value is not an ARN. "arn:aws" is literal text.',
  },
  confirmSync: {
    id: 'configuration.bdaSync.confirmSync',
    defaultMessage: 'Confirm Sync',
    description: "Button in the Sync to BDA dialog that syncs the profile's document classes to the chosen BDA project.",
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

type ProjectChoice = 'linked' | 'create' | 'existing';

export interface BdaSyncConfirmModalProps {
  visible: boolean;
  /**
   * `activate`: activating a BDA profile, which syncs it to its linked project first.
   * `sync`: Sync to BDA on the profile's page, which asks which project to sync to.
   */
  purpose: 'activate' | 'sync';
  /** The profile to sync. */
  profileName: string | null;
  /** The BDA project linked to the profile, if any. */
  linkedProjectArn?: string | null;
  loading?: boolean;
  onDismiss: () => void;
  /**
   * The user confirmed. For `sync`, the project to sync to: the linked project's ARN,
   * an entered ARN, or CREATE_NEW_BDA_PROJECT; for `activate`, nothing.
   */
  onConfirm: (bdaProjectArn?: string) => void;
}

const BdaSyncConfirmModal = ({
  visible,
  purpose,
  profileName,
  linkedProjectArn = null,
  loading = false,
  onDismiss,
  onConfirm,
}: BdaSyncConfirmModalProps): React.JSX.Element => {
  const intl = useIntl();
  const [choice, setChoice] = useState<ProjectChoice>(linkedProjectArn ? 'linked' : 'create');
  const [arnInput, setArnInput] = useState('');

  // Start from the linked project (or a new one) each time the dialog opens.
  useEffect(() => {
    if (!visible) return;
    setChoice(linkedProjectArn ? 'linked' : 'create');
    setArnInput('');
  }, [visible, linkedProjectArn]);

  const handleConfirm = (): void => {
    if (purpose === 'activate') {
      onConfirm();
      return;
    }
    if (choice === 'linked' && linkedProjectArn) onConfirm(linkedProjectArn);
    else if (choice === 'existing') onConfirm(arnInput.trim());
    else onConfirm(CREATE_NEW_BDA_PROJECT);
  };

  const activating = purpose === 'activate';
  const confirmDisabled = activating ? !profileName : choice === 'existing' && !arnInput.trim();

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={intl.formatMessage(activating ? messages.activateHeader : messages.syncHeader)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button variant="primary" onClick={handleConfirm} loading={loading} disabled={confirmDisabled}>
              <FormattedMessage {...(activating ? messages.confirmActivate : messages.confirmSync)} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      {activating ? (
        <Alert type="warning">
          {profileName ? (
            <FormattedMessage {...messages.activateBody} values={{ profile: profileName, strong }} />
          ) : (
            <FormattedMessage {...messages.activateNoProfile} />
          )}
        </Alert>
      ) : (
        <SpaceBetween size="m">
          <Alert type="info">
            <FormattedMessage {...messages.syncBody} values={{ profile: profileName ?? '', strong }} />
          </Alert>
          <FormField label={intl.formatMessage(messages.projectLabel)} description={intl.formatMessage(messages.projectDescription)}>
            <RadioGroup
              value={choice}
              onChange={({ detail }) => {
                setChoice(detail.value as ProjectChoice);
                // Switching to another project starts from the linked one's ARN.
                if (detail.value === 'existing' && linkedProjectArn && !arnInput) setArnInput(linkedProjectArn);
              }}
              items={[
                {
                  value: 'linked',
                  label: intl.formatMessage(messages.linkedLabel),
                  description: linkedProjectArn
                    ? intl.formatMessage(messages.linkedDescription, { arn: linkedProjectArn })
                    : intl.formatMessage(messages.noLinkedProject),
                  disabled: !linkedProjectArn,
                },
                {
                  value: 'create',
                  label: intl.formatMessage(messages.createLabel),
                  description: intl.formatMessage(messages.createDescription),
                },
                {
                  value: 'existing',
                  label: intl.formatMessage(messages.existingLabel),
                  description: intl.formatMessage(messages.existingDescription),
                },
              ]}
            />
          </FormField>
          {choice === 'existing' && (
            <FormField
              label={intl.formatMessage(messages.arnLabel)}
              description={intl.formatMessage(messages.arnDescription)}
              errorText={arnInput && !arnInput.startsWith('arn:aws') ? intl.formatMessage(messages.arnInvalid) : ''}
            >
              <Input
                value={arnInput}
                onChange={({ detail }) => setArnInput(detail.value)}
                placeholder={intl.formatMessage(messages.arnPlaceholder)}
              />
            </FormField>
          )}
        </SpaceBetween>
      )}
    </Modal>
  );
};

export default BdaSyncConfirmModal;
