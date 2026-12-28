// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Syncing a configuration profile's document classes to the blueprints of its project
 * on the Blueprint service the profile selects (Amazon Bedrock Data Automation or
 * Amazon Textract Insights), and the dialog that confirms it. Two places sync:
 * activating a Blueprint-mode profile on the Configuration Profiles list, which syncs
 * first and then activates, and Sync blueprints to project on a profile's page, which
 * asks which blueprint project to sync to. Both confirm in this dialog and send the
 * request through `requestBdaSync`, so the two cannot drift.
 */

import React, { useEffect, useState } from 'react';
import { Alert, Box, Button, FormField, Input, Modal, RadioGroup, SpaceBetween } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type MessageTag, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { syncBlueprints } from '../../graphql/generated';
import type { SyncBlueprintsMutation } from '../../graphql/generated/operation-types';
import { blueprintServiceName, DEFAULT_BLUEPRINT_SERVICE, type BlueprintService } from '../../utils/blueprint-mode';

const client = generateClient();

/** The `bdaProjectArn` that asks the server to create a new blueprint project for the profile. */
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
export type BdaSyncResult = NonNullable<SyncBlueprintsMutation['syncBlueprints']>;

/** Sends one sync. The project ARN the server uses is always saved on the profile. */
export const requestBdaSync = async ({
  versionName,
  direction,
  syncMode = 'replace',
  bdaProjectArn,
}: BdaSyncRequest): Promise<BdaSyncResult | null> => {
  const variables: Record<string, unknown> = { versionName, direction, syncMode, saveArn: true };
  if (bdaProjectArn) variables.bdaProjectArn = bdaProjectArn;
  const result = await client.graphql({ query: syncBlueprints, variables });
  return (result.data.syncBlueprints as BdaSyncResult | null | undefined) ?? null;
};

const messages = defineMessages<{
  cancel: NoMessageValues;
  activateHeader: NoMessageValues;
  activateBody: { readonly profile: string; readonly service: string; readonly strong: MessageTag };
  activateNoProfile: NoMessageValues;
  confirmActivate: NoMessageValues;
  syncHeader: NoMessageValues;
  syncBody: { readonly profile: string; readonly service: string; readonly strong: MessageTag };
  projectLabel: NoMessageValues;
  projectDescription: NoMessageValues;
  linkedLabel: NoMessageValues;
  linkedDescription: { readonly arn: string };
  noLinkedProject: NoMessageValues;
  createLabel: NoMessageValues;
  createDescription: { readonly service: string };
  existingLabel: NoMessageValues;
  existingDescription: { readonly service: string };
  arnLabel: NoMessageValues;
  arnDescription: { readonly service: string };
  arnPlaceholder: NoMessageValues;
  arnPlaceholderTextractInsights: NoMessageValues;
  arnInvalid: NoMessageValues;
  confirmSync: NoMessageValues;
}>({
  cancel: {
    id: 'configuration.bdaSync.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the blueprint sync confirmation dialog without syncing or activating anything.',
  },
  activateHeader: {
    id: 'configuration.bdaSync.activateHeader',
    defaultMessage: 'Confirm Activate Profile',
    description:
      'Header of the dialog that confirms activating a configuration profile in Blueprint mode, which first syncs its blueprints to its project.',
  },
  activateBody: {
    id: 'configuration.bdaSync.activateBody',
    defaultMessage:
      'Activating version <strong>{profile}</strong> will first sync your IDP document classes to blueprints in {service}, then set it as the active configuration profile.',
    description:
      'Warning in the dialog that confirms activating a configuration profile in Blueprint mode. {profile} is the profile name; <strong> marks it in bold. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  activateNoProfile: {
    id: 'configuration.bdaSync.activateNoProfile',
    defaultMessage: 'No version selected. Please select a version to activate.',
    description: 'Warning in the activation dialog when no configuration profile is chosen.',
  },
  confirmActivate: {
    id: 'configuration.bdaSync.confirmActivate',
    defaultMessage: 'Confirm Activate',
    description: "Button that syncs the configuration profile's blueprints to its project and then activates it.",
  },
  syncHeader: {
    id: 'configuration.bdaSync.syncHeader',
    defaultMessage: 'Sync blueprints to project',
    description:
      "Header of the dialog that syncs a configuration profile's document classes to the blueprints of its blueprint project, opened from the Actions menu item of the same name.",
  },
  syncBody: {
    id: 'configuration.bdaSync.syncBody',
    defaultMessage: 'This will sync your IDP document classes as blueprints in {service} for version <strong>{profile}</strong>.',
    description:
      'Information in the Sync blueprints to project dialog. {profile} is the configuration profile name; <strong> marks it in bold. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  projectLabel: {
    id: 'configuration.bdaSync.projectLabel',
    defaultMessage: 'Blueprint project',
    description: 'Label of the choice, in the Sync blueprints to project dialog, of which blueprint project to sync to.',
  },
  projectDescription: {
    id: 'configuration.bdaSync.projectDescription',
    defaultMessage: 'Choose which blueprint project to sync your configuration to.',
    description: 'Hint under the Blueprint project choice in the Sync blueprints to project dialog.',
  },
  linkedLabel: {
    id: 'configuration.bdaSync.linkedLabel',
    defaultMessage: 'Sync to linked project',
    description: 'Sync blueprints to project dialog: the option that updates the blueprint project already linked to the profile.',
  },
  linkedDescription: {
    id: 'configuration.bdaSync.linkedDescription',
    defaultMessage: 'Update blueprints in the linked project: {arn}',
    description: 'Hint of the "Sync to linked project" option. {arn} is the ARN of the linked blueprint project.',
  },
  noLinkedProject: {
    id: 'configuration.bdaSync.noLinkedProject',
    defaultMessage: 'No blueprint project is linked to this version.',
    description: 'Hint of the disabled "Sync to linked project" option when the profile has no linked blueprint project.',
  },
  createLabel: {
    id: 'configuration.bdaSync.createLabel',
    defaultMessage: 'Create a new blueprint project',
    description: 'Sync blueprints to project dialog: the option that creates a new blueprint project for the profile.',
  },
  createDescription: {
    id: 'configuration.bdaSync.createDescription',
    defaultMessage: 'A new {service} project will be created automatically for this configuration profile.',
    description:
      'Hint of the "Create a new blueprint project" option in the Sync blueprints to project dialog. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  existingLabel: {
    id: 'configuration.bdaSync.existingLabel',
    defaultMessage: 'Use a different blueprint project',
    description: 'Sync blueprints to project dialog: the option that syncs to another existing blueprint project, given by its ARN.',
  },
  existingDescription: {
    id: 'configuration.bdaSync.existingDescription',
    defaultMessage: 'Enter the ARN of an existing {service} project to sync to.',
    description:
      'Hint of the "Use a different blueprint project" option in the Sync blueprints to project dialog. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  arnLabel: {
    id: 'configuration.bdaSync.arnLabel',
    defaultMessage: 'Blueprint project ARN',
    description: 'Label of the field, in the Sync blueprints to project dialog, for the ARN of the blueprint project to sync to.',
  },
  arnDescription: {
    id: 'configuration.bdaSync.arnDescription',
    defaultMessage: 'Enter the ARN of the existing {service} project.',
    description:
      'Hint under the Blueprint project ARN field in the Sync blueprints to project dialog. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  arnPlaceholder: {
    id: 'configuration.bdaSync.arnPlaceholder',
    defaultMessage: 'arn:aws:bedrock:us-east-1:123456789012:data-automation-project/...',
    description:
      'Placeholder of the Blueprint project ARN field when the profile selects Amazon Bedrock Data Automation: the shape of its project ARN. Keep it as is.',
  },
  arnPlaceholderTextractInsights: {
    id: 'configuration.bdaSync.arnPlaceholderTextractInsights',
    defaultMessage: 'arn:aws:textract:us-east-1:123456789012:project/...',
    description:
      'Placeholder of the Blueprint project ARN field when the profile selects Amazon Textract Insights: the shape of its project ARN. Keep it as is.',
  },
  arnInvalid: {
    id: 'configuration.bdaSync.arnInvalid',
    defaultMessage: 'ARN must start with arn:aws',
    description: 'Error under the Blueprint project ARN field when the value is not an ARN. "arn:aws" is literal text.',
  },
  confirmSync: {
    id: 'configuration.bdaSync.confirmSync',
    defaultMessage: 'Confirm Sync',
    description:
      "Button in the Sync blueprints to project dialog that syncs the profile's document classes to the chosen blueprint project.",
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

/** The placeholder of a blueprint project ARN field: the shape of a project ARN on `service`. */
export const projectArnPlaceholder = (service: BlueprintService, intl: IntlShape): string =>
  intl.formatMessage(service === 'textract-insights' ? messages.arnPlaceholderTextractInsights : messages.arnPlaceholder);

/** The error under a blueprint project ARN field whose value is not an ARN. */
export const projectArnInvalid = (intl: IntlShape): string => intl.formatMessage(messages.arnInvalid);

type ProjectChoice = 'linked' | 'create' | 'existing';

export interface BdaSyncConfirmModalProps {
  visible: boolean;
  /**
   * `activate`: activating a Blueprint-mode profile, which syncs it to its linked project first.
   * `sync`: Sync blueprints to project on the profile's page, which asks which project to sync to.
   */
  purpose: 'activate' | 'sync';
  /** The profile to sync. */
  profileName: string | null;
  /** The blueprint project linked to the profile, if any. */
  linkedProjectArn?: string | null;
  /** The Blueprint service the profile selects, named in the dialog; the default when omitted. */
  service?: BlueprintService;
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
  service = DEFAULT_BLUEPRINT_SERVICE,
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
  const serviceName = blueprintServiceName(service, intl);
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
            <FormattedMessage {...messages.activateBody} values={{ profile: profileName, service: serviceName, strong }} />
          ) : (
            <FormattedMessage {...messages.activateNoProfile} />
          )}
        </Alert>
      ) : (
        <SpaceBetween size="m">
          <Alert type="info">
            <FormattedMessage {...messages.syncBody} values={{ profile: profileName ?? '', service: serviceName, strong }} />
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
                  description: intl.formatMessage(messages.createDescription, { service: serviceName }),
                },
                {
                  value: 'existing',
                  label: intl.formatMessage(messages.existingLabel),
                  description: intl.formatMessage(messages.existingDescription, { service: serviceName }),
                },
              ]}
            />
          </FormField>
          {choice === 'existing' && (
            <FormField
              label={intl.formatMessage(messages.arnLabel)}
              description={intl.formatMessage(messages.arnDescription, { service: serviceName })}
              errorText={arnInput && !arnInput.startsWith('arn:aws') ? intl.formatMessage(messages.arnInvalid) : ''}
            >
              <Input
                value={arnInput}
                onChange={({ detail }) => setArnInput(detail.value)}
                placeholder={projectArnPlaceholder(service, intl)}
              />
            </FormField>
          )}
        </SpaceBetween>
      )}
    </Modal>
  );
};

export default BdaSyncConfirmModal;
