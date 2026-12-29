// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * CreateConfigProfileModal
 *
 * Creates a brand-new configuration profile as a copy of an existing one:
 * pick a source profile, name the copy, save. The new profile inherits the
 * source's full configuration (Default merged with Custom), so it starts as a
 * true clone rather than an empty shell.
 *
 * Used from the Configuration page's profile table ("Create profile") and from
 * the Discovery panels, so discovered schema can be saved to a fresh profile
 * without leaving the Discovery workflow.
 *
 * This copies the source profile's LAST SAVED state. To capture unsaved edits
 * sitting in the configuration editor, use the editor's
 * "Save current edits as new profile…" action instead.
 */
import React, { useState, useEffect, useCallback } from 'react';
import { createIntl, defineMessages, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { Modal, Box, SpaceBetween, Button, FormField, Input, Select, Alert } from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { deepMerge } from '../../utils/configUtils';
import { getErrorMessage } from '../../utils/errorUtils';
import { useProfileCreateAbility } from './profileCreateScope';

// Words the defaults this file stores, which stay English.
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

const messages = defineMessages<{
  selectSourceError: NoMessageValues;
  enterNameError: NoMessageValues;
  nameCharactersError: NoMessageValues;
  nameLengthError: NoMessageValues;
  nameReservedError: NoMessageValues;
  nameExistsError: { readonly name: string };
  copiedFrom: { readonly name: string };
  createFailed: NoMessageValues;
  unexpectedError: NoMessageValues;
  header: NoMessageValues;
  cancel: NoMessageValues;
  create: NoMessageValues;
  info: NoMessageValues;
  sourceLabel: NoMessageValues;
  sourceDescription: NoMessageValues;
  sourcePlaceholder: NoMessageValues;
  sourceEmpty: NoMessageValues;
  nameLabel: NoMessageValues;
  nameDescription: NoMessageValues;
  nameConstraint: NoMessageValues;
  namePlaceholder: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionDescription: NoMessageValues;
  descriptionPlaceholder: NoMessageValues;
}>({
  selectSourceError: {
    id: 'configuration.createProfile.selectSourceError',
    defaultMessage: 'Please select a source configuration profile to copy from.',
    description:
      'Error in the Create New Configuration Profile dialog when Create profile is chosen with no source profile selected. A configuration profile is a named, saved set of settings and document classes.',
  },
  enterNameError: {
    id: 'configuration.createProfile.enterNameError',
    defaultMessage: 'Please enter a name for the new configuration profile.',
    description: 'Error in the Create New Configuration Profile dialog when the new profile name is empty.',
  },
  nameCharactersError: {
    id: 'configuration.createProfile.nameCharactersError',
    defaultMessage: 'Profile name can only contain letters, numbers, periods, hyphens, and underscores.',
    description: 'Error in the Create New Configuration Profile dialog when the typed profile name holds a character that is not allowed.',
  },
  nameLengthError: {
    id: 'configuration.createProfile.nameLengthError',
    defaultMessage: 'Profile name cannot exceed 50 characters.',
    description: 'Error in the Create New Configuration Profile dialog when the typed profile name is longer than 50 characters.',
  },
  nameReservedError: {
    id: 'configuration.createProfile.nameReservedError',
    defaultMessage: 'Cannot use "default" as a profile name — it is reserved.',
    description:
      'Error in the Create New Configuration Profile dialog when the typed profile name is default, the name of the built-in profile. The word default in quotes is the literal name and is typed by the user.',
  },
  nameExistsError: {
    id: 'configuration.createProfile.nameExistsError',
    defaultMessage: 'A configuration profile named "{name}" already exists. Please choose a different name.',
    description:
      'Error in the Create New Configuration Profile dialog when the typed name is already used by another profile. {name} is the typed profile name, shown as typed.',
  },
  createFailed: {
    id: 'configuration.createProfile.createFailed',
    defaultMessage: 'Failed to create configuration profile.',
    description:
      'Error in the Create New Configuration Profile dialog when saving the new profile failed and the server gave no reason. When the server gives a reason, that text is shown instead.',
  },
  copiedFrom: {
    id: 'configuration.createProfile.copiedFrom',
    defaultMessage: 'Copied from {name}',
    description:
      'The description a new configuration profile gets when none is typed in the Create New Configuration Profile dialog. It is stored with the profile in English, whatever the UI language, and shown later as stored (in the profiles lists). {name} is the source profile name, as stored.',
  },
  unexpectedError: {
    id: 'configuration.createProfile.unexpectedError',
    defaultMessage: 'An unexpected error occurred.',
    description:
      'Error in the Create New Configuration Profile dialog when creating the profile failed for a reason that is not an error message.',
  },
  header: {
    id: 'configuration.createProfile.header',
    defaultMessage: 'Create New Configuration Profile',
    description: 'Title of the dialog that creates a configuration profile as a copy of an existing one.',
  },
  cancel: {
    id: 'configuration.createProfile.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the Create New Configuration Profile dialog without creating anything.',
  },
  create: {
    id: 'configuration.createProfile.create',
    defaultMessage: 'Create profile',
    description: 'Primary button of the Create New Configuration Profile dialog: creates the profile.',
  },
  info: {
    id: 'configuration.createProfile.info',
    defaultMessage:
      'Creates a new, editable configuration profile that inherits its settings and document classes from the selected source profile. The source profile is not modified.',
    description:
      'Information alert at the top of the Create New Configuration Profile dialog, shown unless the screen that opened the dialog supplies its own wording.',
  },
  sourceLabel: {
    id: 'configuration.createProfile.sourceLabel',
    defaultMessage: 'Copy from profile',
    description: 'Label of the drop-down that picks the existing profile to copy, in the Create New Configuration Profile dialog.',
  },
  sourceDescription: {
    id: 'configuration.createProfile.sourceDescription',
    defaultMessage: 'The existing configuration profile to use as the base for the new profile',
    description: 'Help text under the Copy from profile drop-down in the Create New Configuration Profile dialog.',
  },
  sourcePlaceholder: {
    id: 'configuration.createProfile.sourcePlaceholder',
    defaultMessage: 'Select a source profile',
    description: 'Placeholder of the Copy from profile drop-down when no profile is selected.',
  },
  sourceEmpty: {
    id: 'configuration.createProfile.sourceEmpty',
    defaultMessage: 'No configuration profiles available',
    description: 'Shown in the Copy from profile drop-down when there is no profile to choose.',
  },
  nameLabel: {
    id: 'configuration.createProfile.nameLabel',
    defaultMessage: 'New profile name',
    description: 'Label of the field for the name of the new profile, in the Create New Configuration Profile dialog.',
  },
  nameDescription: {
    id: 'configuration.createProfile.nameDescription',
    defaultMessage: 'A unique name for the new configuration profile',
    description:
      'Help text under the New profile name field. An Author whose scope is limited by name patterns sees a sentence naming the allowed names instead.',
  },
  nameConstraint: {
    id: 'configuration.createProfile.nameConstraint',
    defaultMessage: "Letters, numbers, periods, hyphens, underscores. Max 50 characters. Cannot be 'default'.",
    description: 'Constraint text under the New profile name field. The word default is the literal name of the built-in profile.',
  },
  namePlaceholder: {
    id: 'configuration.createProfile.namePlaceholder',
    defaultMessage: 'e.g., my-custom-config',
    description: 'Placeholder of the New profile name field: an example profile name.',
  },
  descriptionLabel: {
    id: 'configuration.createProfile.descriptionLabel',
    defaultMessage: 'Description',
    description: 'Label of the field for the description of the new profile, in the Create New Configuration Profile dialog.',
  },
  descriptionDescription: {
    id: 'configuration.createProfile.descriptionDescription',
    defaultMessage: 'Optional description for the new configuration profile',
    description: 'Help text under the Description field of the Create New Configuration Profile dialog.',
  },
  descriptionPlaceholder: {
    id: 'configuration.createProfile.descriptionPlaceholder',
    defaultMessage: 'Optional description',
    description: 'Placeholder of the Description field of the Create New Configuration Profile dialog.',
  },
});

/**
 * The dialog's error: text already worded, an error that was thrown (worded with `getErrorMessage`), or one
 * of the messages above with its values, worded where it is shown so it follows a language switch.
 */
type DialogError = string | Error | { readonly message: MessageDescriptor; readonly values?: Record<string, string> };

interface CreateConfigProfileModalProps {
  visible: boolean;
  onDismiss: () => void;
  /** Profile to preselect as the source to copy from (e.g. the currently selected profile). */
  defaultSourceVersion?: string | null;
  /**
   * Called with the new profile name after it is successfully created, and the
   * save's warnings: what the profile will not do, although it was saved.
   */
  onCreated: (versionName: string, warnings: string[]) => void;
  /** Replaces the default info-alert wording for callers with extra context. */
  infoText?: React.ReactNode;
}

const CreateConfigProfileModal = ({
  visible,
  onDismiss,
  defaultSourceVersion,
  onCreated,
  infoText,
}: CreateConfigProfileModalProps): React.JSX.Element => {
  const intl = useIntl();
  const { versions, getVersionOptions, fetchVersion, saveAsNewVersion } = useConfigurationVersions();
  // The source profile's name is kept, not its option: an option's label can be catalog text
  // ("production (Active)"), which must follow a language switch.
  const [selectedSourceName, setSelectedSourceName] = useState<string | null>(null);
  const sourceOptions = getVersionOptions();
  const selectedSource: SelectProps.Option | null = sourceOptions.find((option) => option.value === selectedSourceName) ?? null;
  const [newVersionName, setNewVersionName] = useState('');
  const [description, setDescription] = useState('');
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<DialogError | null>(null);
  // An Author scoped by pattern may create only a name one of their patterns
  // matches: the field says which, and checks the name as it is typed.
  const createAbility = useProfileCreateAbility();
  const scopeError = createAbility.nameError(newVersionName);

  // Reset form and preselect the source profile each time the modal opens.
  useEffect(() => {
    if (!visible) return;
    setNewVersionName('');
    setDescription('');
    setCreating(false);
    setError(null);
    const options = getVersionOptions();
    const preselect = defaultSourceVersion
      ? options.find((o) => o.value === defaultSourceVersion)
      : options.find((o) => versions.find((v) => v.versionName === o.value)?.isActive) || options[0];
    setSelectedSourceName(preselect?.value ?? null);
    // Intentionally scoped to open events (visible / defaultSourceVersion).
  }, [visible, defaultSourceVersion]);

  const validate = useCallback((): DialogError | null => {
    if (!selectedSourceName) return { message: messages.selectSourceError };
    const name = newVersionName.trim();
    if (!name) return { message: messages.enterNameError };
    if (!/^[a-zA-Z0-9._-]+$/.test(name)) {
      return { message: messages.nameCharactersError };
    }
    if (name.length > 50) return { message: messages.nameLengthError };
    if (name === 'default') return { message: messages.nameReservedError };
    if (versions.some((v) => v.versionName === name)) {
      return { message: messages.nameExistsError, values: { name } };
    }
    if (scopeError) return scopeError;
    return null;
  }, [selectedSourceName, newVersionName, versions, scopeError]);

  const handleCreate = async () => {
    const validationError = validate();
    if (validationError) {
      setError(validationError);
      return;
    }
    setCreating(true);
    setError(null);
    try {
      // Fetch the source profile's full config (Default + Custom) and deep-merge
      // so the new profile inherits the source's classes and settings.
      const { default: def, custom } = await fetchVersion(selectedSourceName!);
      const defaultConfig = (typeof def === 'string' ? JSON.parse(def || '{}') : def || {}) as Record<string, unknown>;
      const customConfig = (typeof custom === 'string' ? JSON.parse(custom || '{}') : custom || {}) as Record<string, unknown>;
      const fullConfig = deepMerge(defaultConfig, customConfig);

      const name = newVersionName.trim();
      // `copyOf` names the source, so routing rules copied from it unchanged
      // are saved with a warning where the save checks would refuse them (#2365).
      const result = await saveAsNewVersion(
        { ...fullConfig, copyOf: selectedSourceName },
        name,
        // Stored with the profile and read by every user, so in English whatever the UI language.
        description.trim() || englishIntl.formatMessage(messages.copiedFrom, { name: selectedSourceName! }),
      );
      if (!result.success) {
        console.error('Error creating configuration profile:', result.error);
        setError(result.error || { message: messages.createFailed });
        return;
      }
      onCreated(name, result.warnings ?? []);
    } catch (err) {
      console.error('Error creating configuration profile:', err);
      setError(err instanceof Error ? err : { message: messages.unexpectedError });
    } finally {
      setCreating(false);
    }
  };

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={intl.formatMessage(messages.header)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss} disabled={creating}>
              {intl.formatMessage(messages.cancel)}
            </Button>
            <Button
              variant="primary"
              onClick={handleCreate}
              loading={creating}
              disabled={!selectedSource || !newVersionName.trim() || !!scopeError}
            >
              {intl.formatMessage(messages.create)}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="l">
        {error && (
          <Alert type="error" dismissible onDismiss={() => setError(null)}>
            {typeof error === 'string'
              ? error
              : error instanceof Error
                ? getErrorMessage(error, intl)
                : intl.formatMessage(error.message, error.values)}
          </Alert>
        )}

        <Alert type="info">{infoText || intl.formatMessage(messages.info)}</Alert>

        <FormField label={intl.formatMessage(messages.sourceLabel)} description={intl.formatMessage(messages.sourceDescription)}>
          <Select
            selectedOption={selectedSource}
            onChange={({ detail }) => setSelectedSourceName(detail.selectedOption.value ?? null)}
            options={sourceOptions}
            placeholder={intl.formatMessage(messages.sourcePlaceholder)}
            filteringType="auto"
            empty={intl.formatMessage(messages.sourceEmpty)}
          />
        </FormField>

        <FormField
          label={intl.formatMessage(messages.nameLabel)}
          description={createAbility.hint ?? intl.formatMessage(messages.nameDescription)}
          constraintText={intl.formatMessage(messages.nameConstraint)}
          errorText={scopeError || undefined}
        >
          <Input
            value={newVersionName}
            onChange={({ detail }) => setNewVersionName(detail.value)}
            placeholder={intl.formatMessage(messages.namePlaceholder)}
          />
        </FormField>

        <FormField label={intl.formatMessage(messages.descriptionLabel)} description={intl.formatMessage(messages.descriptionDescription)}>
          <Input
            value={description}
            onChange={({ detail }) => setDescription(detail.value)}
            placeholder={intl.formatMessage(messages.descriptionPlaceholder)}
          />
        </FormField>
      </SpaceBetween>
    </Modal>
  );
};

export default CreateConfigProfileModal;
