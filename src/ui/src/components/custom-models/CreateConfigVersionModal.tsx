// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect, useCallback } from 'react';
import { createIntl, defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { generateClient } from '../../api/client-shim';
import { Modal, Box, SpaceBetween, Button, FormField, Input, Select, Checkbox, Alert } from '@cloudscape-design/components';
import { activeProfileLabel } from '../../hooks/use-configuration-versions';
import { describeServerText } from '../../hooks/utils/graphql-error';
import { getErrorMessage } from '../../utils/errorUtils';
import { setClassificationModel } from '../../utils/classification-config';

// Words the default description this dialog saves, which stays English.
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

const messages = defineMessages<{
  fetchProfilesFailed: NoMessageValues;
  selectSource: NoMessageValues;
  enterName: NoMessageValues;
  nameInvalidChars: NoMessageValues;
  nameTooLong: NoMessageValues;
  nameReserved: NoMessageValues;
  nameExists: { readonly name: string };
  selectOneStage: NoMessageValues;
  fetchSourceFailed: NoMessageValues;
  validationFailed: { readonly details: string };
  createFailed: NoMessageValues;
  unexpectedError: NoMessageValues;
  title: NoMessageValues;
  cancel: NoMessageValues;
  create: NoMessageValues;
  intro: NoMessageValues;
  sourceLabel: NoMessageValues;
  sourceDescription: NoMessageValues;
  sourcePlaceholder: NoMessageValues;
  sourceLoading: NoMessageValues;
  sourceEmpty: NoMessageValues;
  nameLabel: NoMessageValues;
  nameDescription: NoMessageValues;
  nameConstraint: NoMessageValues;
  namePlaceholder: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionHelp: NoMessageValues;
  descriptionPlaceholder: { readonly jobName: string };
  defaultDescription: { readonly source: string; readonly jobName: string };
  applyLabel: NoMessageValues;
  applyDescription: NoMessageValues;
  extractionOption: { readonly strong: MessageTag; readonly code: MessageTag };
  classificationOption: { readonly strong: MessageTag };
  noStage: NoMessageValues;
  arnLabel: NoMessageValues;
}>({
  fetchProfilesFailed: {
    id: 'customModels.createConfigVersion.fetchProfilesFailed',
    defaultMessage: 'Failed to fetch configuration profiles.',
    description: 'Error in the Create Configuration Profile dialog when the list of existing profiles could not be loaded.',
  },
  selectSource: {
    id: 'customModels.createConfigVersion.selectSource',
    defaultMessage: 'Please select a source configuration profile.',
    description: 'Validation error: no source profile chosen.',
  },
  enterName: {
    id: 'customModels.createConfigVersion.enterName',
    defaultMessage: 'Please enter a name for the new configuration profile.',
    description: "Validation error: the new profile's name is empty.",
  },
  nameInvalidChars: {
    id: 'customModels.createConfigVersion.nameInvalidChars',
    defaultMessage: 'Profile name can only contain letters, numbers, periods, hyphens, and underscores.',
    description: "Validation error: the new profile's name has a character that is not allowed.",
  },
  nameTooLong: {
    id: 'customModels.createConfigVersion.nameTooLong',
    defaultMessage: 'Profile name cannot exceed 50 characters.',
    description: "Validation error: the new profile's name is longer than 50 characters.",
  },
  nameReserved: {
    id: 'customModels.createConfigVersion.nameReserved',
    defaultMessage: 'Cannot use "default" as a profile name — it is reserved.',
    description: 'Validation error: the new profile is named default. "default" is the reserved profile name and stays as is.',
  },
  nameExists: {
    id: 'customModels.createConfigVersion.nameExists',
    defaultMessage: 'A configuration profile named "{name}" already exists. Please choose a different name.',
    description: 'Validation error: a profile with this name exists. {name} is the name typed, for example my-config-custom.',
  },
  selectOneStage: {
    id: 'customModels.createConfigVersion.selectOneStage',
    defaultMessage: 'Please select at least one option: Extraction or Classification.',
    description: 'Validation error: neither the Extraction nor the Classification checkbox is ticked.',
  },
  fetchSourceFailed: {
    id: 'customModels.createConfigVersion.fetchSourceFailed',
    defaultMessage: 'Failed to fetch source configuration.',
    description: "Error when the chosen source profile's configuration could not be read and the server gave no reason.",
  },
  validationFailed: {
    id: 'customModels.createConfigVersion.validationFailed',
    defaultMessage: 'Configuration validation failed: {details}',
    description:
      "Error when the server rejects the new profile. {details} is the server's list of problems, such as extraction.model: invalid value; separated by semicolons. It is not translated.",
  },
  createFailed: {
    id: 'customModels.createConfigVersion.createFailed',
    defaultMessage: 'Failed to create configuration profile.',
    description: 'Error when the new profile could not be saved and the server gave no reason.',
  },
  unexpectedError: {
    id: 'customModels.createConfigVersion.unexpectedError',
    defaultMessage: 'An unexpected error occurred.',
    description: 'Error when something unexpected failed while creating the profile.',
  },
  title: {
    id: 'customModels.createConfigVersion.title',
    defaultMessage: 'Create Configuration Profile with Custom Model',
    description: 'Title of the dialog opened by Create Config Profile on the fine-tuning job page.',
  },
  cancel: {
    id: 'customModels.createConfigVersion.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the dialog without creating. Short.',
  },
  create: {
    id: 'customModels.createConfigVersion.create',
    defaultMessage: 'Create profile',
    description: 'Button that creates the configuration profile. Short.',
  },
  intro: {
    id: 'customModels.createConfigVersion.intro',
    defaultMessage:
      'This will create a new configuration profile based on an existing one, with the custom model deployment ARN automatically set for the selected pipeline stages.',
    description: 'Information alert at the top of the dialog. ARN is the AWS term and stays.',
  },
  sourceLabel: {
    id: 'customModels.createConfigVersion.sourceLabel',
    defaultMessage: 'Source Configuration Profile',
    description: 'Field label: the existing profile to copy.',
  },
  sourceDescription: {
    id: 'customModels.createConfigVersion.sourceDescription',
    defaultMessage: 'Select the existing configuration profile to copy as the base for the new profile',
    description: 'Help text under the Source Configuration Profile field.',
  },
  sourcePlaceholder: {
    id: 'customModels.createConfigVersion.sourcePlaceholder',
    defaultMessage: 'Select a configuration profile',
    description: 'Placeholder of the source profile drop-down.',
  },
  sourceLoading: {
    id: 'customModels.createConfigVersion.sourceLoading',
    defaultMessage: 'Loading configuration profiles...',
    description: 'Text shown in the source profile drop-down while profiles load.',
  },
  sourceEmpty: {
    id: 'customModels.createConfigVersion.sourceEmpty',
    defaultMessage: 'No configuration profiles available',
    description: 'Text shown in the source profile drop-down when there are no profiles.',
  },
  nameLabel: {
    id: 'customModels.createConfigVersion.nameLabel',
    defaultMessage: 'New Profile Name',
    description: 'Field label: the name of the profile to create.',
  },
  nameDescription: {
    id: 'customModels.createConfigVersion.nameDescription',
    defaultMessage: 'A unique name for the new configuration profile (letters, numbers, hyphens, underscores)',
    description: 'Help text under the New Profile Name field.',
  },
  nameConstraint: {
    id: 'customModels.createConfigVersion.nameConstraint',
    defaultMessage: "Max 50 characters. Cannot be 'default'.",
    description: "Constraint text under the New Profile Name field. 'default' is the reserved profile name and stays as is.",
  },
  namePlaceholder: {
    id: 'customModels.createConfigVersion.namePlaceholder',
    defaultMessage: 'e.g., my-config-with-custom-model',
    description: 'Example shown inside the empty New Profile Name field. The name is an example identifier.',
  },
  descriptionLabel: {
    id: 'customModels.createConfigVersion.descriptionLabel',
    defaultMessage: 'Description',
    description: 'Field label: the description of the new profile. Short.',
  },
  descriptionHelp: {
    id: 'customModels.createConfigVersion.descriptionHelp',
    defaultMessage: 'Optional description for the new configuration profile',
    description: 'Help text under the Description field.',
  },
  descriptionPlaceholder: {
    id: 'customModels.createConfigVersion.descriptionPlaceholder',
    defaultMessage: 'Created from source config with custom model from "{jobName}"',
    description:
      "Example shown inside the empty Description field. {jobName} is the fine-tuning job's name, for example invoice-extraction-v1.",
  },
  defaultDescription: {
    id: 'customModels.createConfigVersion.defaultDescription',
    defaultMessage: 'Created from {source} with custom model deployment from job "{jobName}"',
    description:
      "Description saved with the new configuration profile when the Description field is left empty; it is saved in English, whatever the UI language, and the profile lists show it later as saved. {source} is the source profile's name, for example default; {jobName} is the fine-tuning job's name, for example invoice-extraction-v1.",
  },
  applyLabel: {
    id: 'customModels.createConfigVersion.applyLabel',
    defaultMessage: 'Apply Custom Model To',
    description: 'Field label above the Extraction and Classification checkboxes.',
  },
  applyDescription: {
    id: 'customModels.createConfigVersion.applyDescription',
    defaultMessage: 'Select which pipeline stages should use the custom model deployment ARN',
    description: 'Help text under the Apply Custom Model To field. ARN is the AWS term and stays.',
  },
  extractionOption: {
    id: 'customModels.createConfigVersion.extractionOption',
    defaultMessage: '<strong>Extraction</strong> — Set <code>extraction.model</code> to the custom model deployment ARN',
    description:
      'Label of the Extraction checkbox. The strong tag makes the first word bold; the code tag wraps a configuration key that must stay exactly extraction.model. ARN is the AWS term.',
  },
  classificationOption: {
    id: 'customModels.createConfigVersion.classificationOption',
    defaultMessage:
      '<strong>Classification</strong> — Use the custom model deployment ARN for the call that assigns the class (Split and classify together, or Split first, then classify each section → Section classification)',
    description:
      "Label of the Classification checkbox. The strong tag makes the first word bold. The names in the parentheses are the Classification setting's choices and must match their translations in the configuration editor.",
  },
  noStage: {
    id: 'customModels.createConfigVersion.noStage',
    defaultMessage: 'Please select at least one pipeline stage (Extraction or Classification).',
    description: 'Warning shown when neither checkbox is ticked.',
  },
  arnLabel: {
    id: 'customModels.createConfigVersion.arnLabel',
    defaultMessage: 'Custom Model Deployment ARN',
    description: 'Label above the deployment ARN shown in the dialog. ARN is the AWS term and stays.',
  },
});

// An error that is already the element to show, so a text this dialog wrote follows the language
// chosen after it was raised, while a server text stays as the server sent it, with the codes
// describeServerText knows worded in the UI's language.
class ShownError extends Error {
  constructor(readonly shown: React.ReactNode) {
    super(typeof shown === 'string' ? shown : 'ShownError');
  }
}

// A server's text worded when shown, for a callback that has no `intl` of its own: the codes
// describeServerText knows read in the UI's language, any other text as the server sent it.
const ServerText = ({ text }: { text: string }): React.JSX.Element => <>{describeServerText(text, useIntl())}</>;

interface SelectOption {
  label: string;
  value: string;
  description?: string;
}

interface ConfigVersion {
  versionName: string;
  isActive?: boolean;
  description?: string;
}

interface CreateConfigVersionModalProps {
  visible: boolean;
  onDismiss: () => void;
  deploymentArn: string;
  jobName: string;
  onSuccess: (versionName: string) => void;
}

const CreateConfigVersionModal = ({
  visible,
  onDismiss,
  deploymentArn,
  jobName,
  onSuccess,
}: CreateConfigVersionModalProps): React.JSX.Element => {
  const intl = useIntl();
  const { formatMessage } = intl;
  const [configVersions, setConfigVersions] = useState<ConfigVersion[]>([]);
  const [versionsLoading, setVersionsLoading] = useState(false);
  // The chosen profile's name only: its option is built from the current list at render, so the
  // label (« {name} (actif) » for the active one) follows a language switch.
  const [sourceVersionName, setSourceVersionName] = useState<string | null>(null);
  const [newVersionName, setNewVersionName] = useState('');
  const [useForExtraction, setUseForExtraction] = useState(true);
  const [useForClassification, setUseForClassification] = useState(false);
  const [creating, setCreating] = useState(false);
  // An element or a server's text, formatted when rendered.
  const [error, setError] = useState<React.ReactNode>(null);
  const [description, setDescription] = useState('');

  // Fetch configuration profiles when modal opens
  const fetchConfigVersions = useCallback(async () => {
    setVersionsLoading(true);
    try {
      const client = generateClient();
      const response = (await client.graphql({
        query: `
          query GetConfigVersions {
            getConfigVersions {
              success
              versions {
                versionName
                isActive
                description
              }
              error {
                type
                message
              }
            }
          }
        `,
      })) as { data: { getConfigVersions?: { success: boolean; versions?: ConfigVersion[]; error?: { message: string } } } };

      const data = response.data.getConfigVersions;
      if (data?.success && data.versions) {
        setConfigVersions(data.versions);
      } else {
        setError(data?.error?.message ? <ServerText text={data.error.message} /> : <FormattedMessage {...messages.fetchProfilesFailed} />);
      }
    } catch (err) {
      console.error('Error fetching configuration profiles:', err);
      setError(<FormattedMessage {...messages.fetchProfilesFailed} />);
    } finally {
      setVersionsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (visible) {
      fetchConfigVersions();
      // Reset form state
      setSourceVersionName(null);
      setNewVersionName('');
      setUseForExtraction(true);
      setUseForClassification(false);
      setCreating(false);
      setError(null);
      setDescription('');
    }
  }, [visible, fetchConfigVersions]);

  // Auto-generate a suggested version name based on job name
  useEffect(() => {
    if (visible && jobName && !newVersionName) {
      // Sanitize job name for use as version name: letters, numbers,
      // periods, hyphens, underscores
      const sanitized = jobName
        .replace(/[^a-zA-Z0-9._-]/g, '-')
        .replace(/-+/g, '-')
        .substring(0, 40);
      setNewVersionName(`${sanitized}-custom`);
    }
  }, [visible, jobName]);

  const versionOptions: SelectOption[] = [...configVersions]
    .sort((a, b) => a.versionName.localeCompare(b.versionName, undefined, { numeric: true, sensitivity: 'base' }))
    .map((v) => ({
      label: v.isActive ? activeProfileLabel(intl, v.versionName) : v.versionName,
      value: v.versionName,
      description: v.description || undefined,
    }));
  const selectedSourceOption = versionOptions.find((option) => option.value === sourceVersionName) ?? null;

  const validateForm = (): React.ReactNode => {
    if (!selectedSourceOption) {
      return <FormattedMessage {...messages.selectSource} />;
    }
    if (!newVersionName.trim()) {
      return <FormattedMessage {...messages.enterName} />;
    }
    if (!/^[a-zA-Z0-9._-]+$/.test(newVersionName)) {
      return <FormattedMessage {...messages.nameInvalidChars} />;
    }
    if (newVersionName.length > 50) {
      return <FormattedMessage {...messages.nameTooLong} />;
    }
    if (newVersionName === 'default') {
      return <FormattedMessage {...messages.nameReserved} />;
    }
    // Check if version name already exists
    if (configVersions.some((v) => v.versionName === newVersionName)) {
      return <FormattedMessage {...messages.nameExists} values={{ name: newVersionName }} />;
    }
    if (!useForExtraction && !useForClassification) {
      return <FormattedMessage {...messages.selectOneStage} />;
    }
    return null;
  };

  const handleCreate = async () => {
    const validationError = validateForm();
    if (validationError) {
      setError(validationError);
      return;
    }

    setCreating(true);
    setError(null);

    try {
      const client = generateClient();

      // Step 1: Fetch the source configuration profile's full configuration
      const configResponse = (await client.graphql({
        query: `
          query GetConfigVersion($versionName: String!) {
            getConfigVersion(versionName: $versionName) {
              success
              Schema
              Default
              Custom
              error {
                type
                message
              }
            }
          }
        `,
        variables: { versionName: selectedSourceOption!.value },
      })) as {
        data: {
          getConfigVersion?: {
            success: boolean;
            Default: string;
            Custom: string;
            error?: { message: string };
          };
        };
      };

      const configData = configResponse.data.getConfigVersion;
      if (!configData?.success) {
        throw new ShownError(
          configData?.error?.message ? (
            describeServerText(configData.error.message, intl)
          ) : (
            <FormattedMessage {...messages.fetchSourceFailed} />
          ),
        );
      }

      // Parse the Default and Custom configs
      const defaultConfig = typeof configData.Default === 'string' ? JSON.parse(configData.Default) : configData.Default || {};
      const customConfig = typeof configData.Custom === 'string' ? JSON.parse(configData.Custom) : configData.Custom || {};

      // Deep merge default + custom to get the full config (same as frontend merge pattern)
      const fullConfig = deepMerge(defaultConfig, customConfig);

      // Step 2: Apply the custom model deployment ARN
      if (useForExtraction) {
        if (!fullConfig.extraction) {
          fullConfig.extraction = {};
        }
        (fullConfig.extraction as Record<string, unknown>).model = deploymentArn;
      }

      if (useForClassification) {
        if (!fullConfig.classification) {
          fullConfig.classification = {};
        }
        // The call that assigns the class under the active strategy.
        setClassificationModel(fullConfig.classification as Record<string, unknown>, deploymentArn);
      }

      // Step 3: Save as a new profile using the existing updateConfiguration mutation
      // with the saveAsVersion flag
      const configWithFlag = {
        ...fullConfig,
        saveAsVersion: true,
      };

      const updateResponse = (await client.graphql({
        query: `
          mutation UpdateConfiguration($versionName: String!, $customConfig: AWSJSON!, $description: String) {
            updateConfiguration(versionName: $versionName, customConfig: $customConfig, description: $description) {
              success
              message
              error {
                type
                message
                validationErrors {
                  field
                  message
                  type
                }
              }
            }
          }
        `,
        variables: {
          versionName: newVersionName,
          customConfig: JSON.stringify(configWithFlag),
          // Saved with the profile and read by every user in the profile lists, so in English whatever the UI language.
          description:
            description || englishIntl.formatMessage(messages.defaultDescription, { source: selectedSourceOption!.value, jobName }),
        },
      })) as {
        data: {
          updateConfiguration?: {
            success: boolean;
            message?: string;
            error?: { message: string; validationErrors?: { field: string; message: string }[] };
          };
        };
      };

      const updateData = updateResponse.data.updateConfiguration;
      if (!updateData?.success) {
        const validationErrors = updateData?.error?.validationErrors;
        if (validationErrors && validationErrors.length > 0) {
          const errorDetails = validationErrors.map((e) => `${e.field}: ${e.message}`).join('; ');
          throw new ShownError(<FormattedMessage {...messages.validationFailed} values={{ details: errorDetails }} />);
        }
        throw new ShownError(
          updateData?.error?.message ? describeServerText(updateData.error.message, intl) : <FormattedMessage {...messages.createFailed} />,
        );
      }

      onSuccess(newVersionName);
    } catch (err) {
      console.error('Error creating configuration profile:', err);
      setError(
        err instanceof ShownError ? (
          err.shown
        ) : err instanceof Error ? (
          getErrorMessage(err, intl)
        ) : (
          <FormattedMessage {...messages.unexpectedError} />
        ),
      );
    } finally {
      setCreating(false);
    }
  };

  const atLeastOneChecked = useForExtraction || useForClassification;

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      // Large rather than the default medium, for the Description field below (its comment).
      size="large"
      header={formatMessage(messages.title)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss} disabled={creating}>
              {formatMessage(messages.cancel)}
            </Button>
            <Button
              variant="primary"
              onClick={handleCreate}
              loading={creating}
              disabled={!selectedSourceOption || !newVersionName.trim() || !atLeastOneChecked}
            >
              {formatMessage(messages.create)}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="l">
        {error && (
          <Alert type="error" dismissible onDismiss={() => setError(null)}>
            {error}
          </Alert>
        )}

        <Alert type="info">{formatMessage(messages.intro)}</Alert>

        <FormField label={formatMessage(messages.sourceLabel)} description={formatMessage(messages.sourceDescription)}>
          <Select
            selectedOption={selectedSourceOption}
            onChange={({ detail }) => setSourceVersionName(detail.selectedOption.value ?? null)}
            options={versionOptions}
            placeholder={formatMessage(messages.sourcePlaceholder)}
            loadingText={formatMessage(messages.sourceLoading)}
            statusType={versionsLoading ? 'loading' : 'finished'}
            empty={formatMessage(messages.sourceEmpty)}
            filteringType="auto"
          />
        </FormField>

        <FormField
          label={formatMessage(messages.nameLabel)}
          description={formatMessage(messages.nameDescription)}
          constraintText={formatMessage(messages.nameConstraint)}
        >
          <Input
            value={newVersionName}
            onChange={({ detail }) => setNewVersionName(detail.value)}
            placeholder={formatMessage(messages.namePlaceholder)}
          />
        </FormField>

        {/* Across the large dialog: the French placeholder, « Créé à partir de la configuration source
            avec le modèle personnalisé de « invoice-extraction-v1 » », is 624 px wide with that job
            name, and the medium dialog gave the field 534, so it was cut. The large dialog alone
            gives a field 487, as its fields keep room beside them; stretched, this one gets 754.
            The English placeholder (492 px) fitted in the medium dialog. */}
        <FormField label={formatMessage(messages.descriptionLabel)} description={formatMessage(messages.descriptionHelp)} stretch>
          <Input
            value={description}
            onChange={({ detail }) => setDescription(detail.value)}
            placeholder={formatMessage(messages.descriptionPlaceholder, { jobName })}
          />
        </FormField>

        <FormField label={formatMessage(messages.applyLabel)} description={formatMessage(messages.applyDescription)}>
          <SpaceBetween size="xs">
            <Checkbox checked={useForExtraction} onChange={({ detail }) => setUseForExtraction(detail.checked)}>
              <FormattedMessage
                {...messages.extractionOption}
                values={{ strong: (chunks) => <strong>{chunks}</strong>, code: (chunks) => <code>{chunks}</code> }}
              />
            </Checkbox>
            <Checkbox checked={useForClassification} onChange={({ detail }) => setUseForClassification(detail.checked)}>
              <FormattedMessage {...messages.classificationOption} values={{ strong: (chunks) => <strong>{chunks}</strong> }} />
            </Checkbox>
          </SpaceBetween>
        </FormField>

        {!atLeastOneChecked && <Alert type="warning">{formatMessage(messages.noStage)}</Alert>}

        <FormField label={formatMessage(messages.arnLabel)}>
          <Box variant="code" fontSize="body-s">
            {deploymentArn}
          </Box>
        </FormField>
      </SpaceBetween>
    </Modal>
  );
};

/**
 * Deep merge utility - merges source into target recursively.
 * Source values override target values. Arrays are replaced, not merged.
 */
function deepMerge(target: Record<string, unknown>, source: Record<string, unknown>): Record<string, unknown> {
  const result = { ...target };

  for (const key of Object.keys(source)) {
    const sourceVal = source[key];
    const targetVal = result[key];

    if (
      sourceVal &&
      typeof sourceVal === 'object' &&
      !Array.isArray(sourceVal) &&
      targetVal &&
      typeof targetVal === 'object' &&
      !Array.isArray(targetVal)
    ) {
      result[key] = deepMerge(targetVal as Record<string, unknown>, sourceVal as Record<string, unknown>);
    } else {
      result[key] = sourceVal;
    }
  }

  return result;
}

export default CreateConfigVersionModal;
