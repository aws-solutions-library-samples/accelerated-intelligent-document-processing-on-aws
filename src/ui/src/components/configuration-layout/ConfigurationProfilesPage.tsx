// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Configuration › View/Edit Configuration: the Configuration Profiles list
 * (`/documents/config`). Here profiles are listed, compared, activated, imported,
 * created and deleted, and a profile's revision history is opened. Opening a profile
 * goes to its own page (`/documents/config/<profile>`, ConfigurationLayout), where it
 * is edited.
 *
 * A link that names a tab or a class to highlight but no profile (an earlier link that
 * meant "the profile open now") is sent to the active profile's page with them.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { Alert, Box, Button, Container, FormField, Header, Icon, Input, Modal, SpaceBetween } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import yaml from 'js-yaml';
import { ConsoleLogger } from 'aws-amplify/utils';

import SafeMarkdown from '../common/SafeMarkdown';
import ResizableModal from '../common/ResizableModal';
import CreateConfigProfileModal from '../common/CreateConfigProfileModal';
import NoConfigProfilesInScopeAlert from '../common/NoConfigProfilesInScopeAlert';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import useConfigurationLibrary from '../../hooks/use-configuration-library';
import useUserRole from '../../hooks/use-user-role';
import { useProfileCreateAbility } from '../common/profileCreateScope';
import useSettingsContext from '../../contexts/settings';
import useAppContext from '../../contexts/app';
import { deepMerge } from '../../utils/configUtils';
import { chooseOpeningProfile } from '../../utils/readable-profile';
import { parseConfigurationData } from '../../graphql/awsjson-parsers';
import {
  DEFAULT_SECTION_SPLITTING,
  SECTION_SPLITTING_VALUES,
  flatClassificationKeysIn,
  pageLimitBecomesOneDocument,
  unknownSectionSplittingIn,
} from '../../utils/classification-config';
import { configurationProfilePath } from '../../routes/constants';
import { describeApiError, describeServerText } from '../../hooks/utils/graphql-error';
import { getErrorMessage } from '../../utils/errorUtils';
import ConfigurationVersionsTable from './ConfigurationVersionsTable';
import ConfigRevisionHistoryPanel from './ConfigRevisionHistoryPanel';
import ConfigurationComparison from './ConfigurationComparison';
import BdaSyncConfirmModal, { requestBdaSync } from './BdaSyncConfirmModal';
import { blueprintService, usesAwsBlueprints, type BlueprintService } from '../../utils/blueprint-mode';

const logger = new ConsoleLogger('ConfigurationProfilesPage');

type Strong = { readonly strong: MessageTag };

const messages = defineMessages<{
  header: NoMessageValues;
  loadErrorHeader: NoMessageValues;
  retry: NoMessageValues;
  cancel: NoMessageValues;
  close: NoMessageValues;
  created: { readonly profile: string };
  syncErrorHeader: NoMessageValues;
  syncFailedGeneric: NoMessageValues;
  syncAction: NoMessageValues;
  activateErrorHeader: NoMessageValues;
  activateAction: NoMessageValues;
  deleteErrorHeader: NoMessageValues;
  deleteAction: NoMessageValues;
  importErrorHeader: NoMessageValues;
  compareHeader: NoMessageValues;
  importSourceHeader: NoMessageValues;
  importFromFile: NoMessageValues;
  importFromLibrary: NoMessageValues;
  libraryHeader: { readonly pattern: string };
  libraryPatternFallback: NoMessageValues;
  libraryEmpty: { readonly pattern: string };
  libraryFormat: { readonly format: string };
  libraryReadme: NoMessageValues;
  librarySelect: NoMessageValues;
  readmeHeader: { readonly name: string };
  readmeBack: NoMessageValues;
  readmeImport: NoMessageValues;
  migrationHeader: NoMessageValues;
  migrationConfirm: NoMessageValues;
  migrationIntro: NoMessageValues;
  migrationWhatHeader: NoMessageValues;
  migrationConverted: NoMessageValues;
  migrationPreserved: NoMessageValues;
  migrationSaved: NoMessageValues;
  migrationReview: NoMessageValues;
  migrationProceedHint: Strong;
  migrationDescription: NoMessageValues;
  createHeader: NoMessageValues;
  createConfirm: NoMessageValues;
  loadedHeader: NoMessageValues;
  loadedBody: NoMessageValues;
  flatKeysHeader: NoMessageValues;
  flatKeysBody: { readonly keys: string };
  flatKeysBodyPageLimit: { readonly keys: string };
  sectionSplittingHeader: NoMessageValues;
  sectionSplittingBody: { readonly value: string; readonly values: string; readonly fallback: string };
  nameLabel: NoMessageValues;
  namePlaceholder: NoMessageValues;
  nameTooLong: NoMessageValues;
  nameInvalid: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionPlaceholder: NoMessageValues;
  descriptionTooLong: NoMessageValues;
  createFailed: NoMessageValues;
  invalidFile: NoMessageValues;
  invalidFormat: NoMessageValues;
  importFailed: { readonly message: string };
  patternNotConfigured: NoMessageValues;
  libraryLoadFailed: { readonly message: string };
  libraryFileMissing: { readonly path: string };
}>({
  header: {
    id: 'configuration.profiles.header',
    defaultMessage: 'Configuration Profiles',
    description: 'Header of the Configuration Profiles page (Configuration › View/Edit Configuration) while it cannot list the profiles.',
  },
  loadErrorHeader: {
    id: 'configuration.profiles.loadErrorHeader',
    defaultMessage: 'Error loading configuration profiles',
    description: 'Header of the error on the Configuration Profiles page when the profile list could not be read.',
  },
  retry: {
    id: 'configuration.profiles.retry',
    defaultMessage: 'Retry',
    description: 'Button that reads the configuration profile list again after it failed.',
  },
  cancel: {
    id: 'configuration.profiles.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes a dialog of the Configuration Profiles page without doing anything.',
  },
  close: {
    id: 'configuration.profiles.close',
    defaultMessage: 'Close',
    description: 'Button that closes the profile comparison dialog of the Configuration Profiles page.',
  },
  created: {
    id: 'configuration.profiles.created',
    defaultMessage: 'Created configuration profile "{profile}".',
    description: 'Confirmation after a configuration profile was created as a copy of another. {profile} is the new profile name.',
  },
  syncErrorHeader: {
    id: 'configuration.profiles.syncErrorHeader',
    defaultMessage: 'Blueprint sync error',
    description:
      'Header of the error shown when activating a configuration profile in Blueprint mode could not first sync its document classes to its blueprint project.',
  },
  syncFailedGeneric: {
    id: 'configuration.profiles.syncFailedGeneric',
    defaultMessage: 'Sync operation failed',
    description: 'Error when the blueprint sync before activating a profile failed and the server gave no reason.',
  },
  syncAction: {
    id: 'configuration.profiles.syncAction',
    defaultMessage: "sync this profile's blueprints",
    description:
      'Infinitive verb phrase completing "Failed to …" or "You do not have permission to …", when the blueprint sync that runs before a profile in Blueprint mode is activated failed.',
  },
  activateErrorHeader: {
    id: 'configuration.profiles.activateErrorHeader',
    defaultMessage: 'Profile not activated',
    description: 'Header of the error shown on the Configuration Profiles list when activating a profile failed or was refused.',
  },
  activateAction: {
    id: 'configuration.profiles.activateAction',
    defaultMessage: 'activate this configuration profile',
    description: 'Infinitive verb phrase completing "Failed to …" or "You do not have permission to …", when activating a profile failed.',
  },
  deleteErrorHeader: {
    id: 'configuration.profiles.deleteErrorHeader',
    defaultMessage: 'Profiles not deleted',
    description:
      'Header of the error shown on the Configuration Profiles list when deleting the selected profiles failed or was refused. Profiles deleted before the failure stay deleted.',
  },
  deleteAction: {
    id: 'configuration.profiles.deleteAction',
    defaultMessage: 'delete configuration profiles',
    description: 'Infinitive verb phrase completing "Failed to …" or "You do not have permission to …", when deleting profiles failed.',
  },
  importErrorHeader: {
    id: 'configuration.profiles.importErrorHeader',
    defaultMessage: 'Import Error',
    description: 'Header of the error shown when importing a configuration as a new profile failed.',
  },
  compareHeader: {
    id: 'configuration.profiles.compareHeader',
    defaultMessage: 'Configuration Comparison',
    description: 'Header of the dialog that compares the selected configuration profiles side by side.',
  },
  importSourceHeader: {
    id: 'configuration.profiles.importSourceHeader',
    defaultMessage: 'Import as New Profile',
    description: 'Header of the dialog that asks where to import a new configuration profile from.',
  },
  importFromFile: {
    id: 'configuration.profiles.importFromFile',
    defaultMessage: 'Import from Local File',
    description: 'Button that imports a new configuration profile from a JSON or YAML file on this computer.',
  },
  importFromLibrary: {
    id: 'configuration.profiles.importFromLibrary',
    defaultMessage: 'Import from Configuration Library',
    description: 'Button that imports a new configuration profile from the configuration library shipped with the solution.',
  },
  libraryHeader: {
    id: 'configuration.profiles.libraryHeader',
    defaultMessage: 'Configuration Library - {pattern}',
    description: 'Header of the configuration library browser. {pattern} is the processing pattern the stack runs.',
  },
  libraryPatternFallback: {
    id: 'configuration.profiles.libraryPatternFallback',
    defaultMessage: 'Pattern',
    description: 'Stands in for the processing pattern name in the library browser header when the stack setting is missing.',
  },
  libraryEmpty: {
    id: 'configuration.profiles.libraryEmpty',
    defaultMessage: 'No configurations found for {pattern} in the Config Library',
    description: 'Shown in the configuration library browser when it holds nothing for the pattern. {pattern} is the processing pattern.',
  },
  libraryFormat: {
    id: 'configuration.profiles.libraryFormat',
    defaultMessage: 'Format: {format}',
    description: 'File format of a configuration in the library browser. {format} is JSON or YAML.',
  },
  libraryReadme: {
    id: 'configuration.profiles.libraryReadme',
    defaultMessage: 'README available',
    description: 'Note on a configuration in the library browser that has a README, which opens before it is imported.',
  },
  librarySelect: {
    id: 'configuration.profiles.librarySelect',
    defaultMessage: 'Select',
    description: 'Button that chooses one configuration in the library browser to import.',
  },
  readmeHeader: {
    id: 'configuration.profiles.readmeHeader',
    defaultMessage: 'Configuration: {name}',
    description: "Header of the dialog that shows a library configuration's README before import. {name} is the configuration's name.",
  },
  readmeBack: {
    id: 'configuration.profiles.readmeBack',
    defaultMessage: 'Go Back',
    description: 'Button in the README dialog that returns to the configuration library browser.',
  },
  readmeImport: {
    id: 'configuration.profiles.readmeImport',
    defaultMessage: 'Import This Configuration',
    description: 'Button in the README dialog that imports the library configuration as a new profile.',
  },
  migrationHeader: {
    id: 'configuration.profiles.migrationHeader',
    defaultMessage: 'Configuration Migration Required',
    description: 'Header of the dialog shown when an imported configuration uses the legacy format and must be converted.',
  },
  migrationConfirm: {
    id: 'configuration.profiles.migrationConfirm',
    defaultMessage: 'Save and Migrate',
    description: 'Button that converts a legacy configuration being imported to the current format.',
  },
  migrationIntro: {
    id: 'configuration.profiles.migrationIntro',
    defaultMessage:
      'The configuration file you are importing uses a legacy format that needs to be migrated to the current JSON Schema format.',
    description: 'Explanation in the migration dialog for an imported legacy configuration.',
  },
  migrationProceedHint: {
    id: 'configuration.profiles.migrationProceedHint',
    defaultMessage:
      'Click <strong>Save and Migrate</strong> to proceed with the migration, or <strong>Cancel</strong> to abort the import.',
    description: 'Last line of the migration dialog. <strong> marks the two button names in bold.',
  },
  migrationWhatHeader: {
    id: 'configuration.profiles.migrationWhatHeader',
    defaultMessage: 'What will happen',
    description: 'Header of the list, in the migration dialog, of what converting the imported configuration does.',
  },
  migrationConverted: {
    id: 'configuration.profiles.migrationConverted',
    defaultMessage: 'The configuration will be automatically converted to the new format',
    description: 'Item of the "What will happen" list in the migration dialog.',
  },
  migrationPreserved: {
    id: 'configuration.profiles.migrationPreserved',
    defaultMessage: 'All your settings and document classes will be preserved',
    description: 'Item of the "What will happen" list in the migration dialog.',
  },
  migrationSaved: {
    id: 'configuration.profiles.migrationSaved',
    defaultMessage: 'The migrated configuration will be saved to the database',
    description: 'Item of the "What will happen" list in the migration dialog.',
  },
  migrationReview: {
    id: 'configuration.profiles.migrationReview',
    defaultMessage: 'You can review the changes after migration',
    description: 'Item of the "What will happen" list in the migration dialog.',
  },
  migrationDescription: {
    id: 'configuration.profiles.migrationDescription',
    defaultMessage: 'Migrated from legacy format',
    description:
      'Description prefilled for a profile imported from a legacy-format configuration; the user may change it before the profile is created.',
  },
  createHeader: {
    id: 'configuration.profiles.createHeader',
    defaultMessage: 'Create New Profile',
    description: 'Header of the dialog that names a new configuration profile made from an imported configuration.',
  },
  createConfirm: {
    id: 'configuration.profiles.createConfirm',
    defaultMessage: 'Create profile',
    description: 'Button that creates the new configuration profile from the imported configuration.',
  },
  loadedHeader: {
    id: 'configuration.profiles.loadedHeader',
    defaultMessage: 'Configuration Loaded',
    description: 'Header of the note, in the Create New Profile dialog, that the imported configuration was read.',
  },
  loadedBody: {
    id: 'configuration.profiles.loadedBody',
    defaultMessage: 'Configuration successfully loaded and ready to be saved as a new version.',
    description: 'Note in the Create New Profile dialog that the imported configuration was read.',
  },
  flatKeysHeader: {
    id: 'configuration.profiles.flatKeysHeader',
    defaultMessage: 'Classification settings will be converted',
    description: 'Header of the note, in the Create New Profile dialog, that the file uses the earlier classification layout.',
  },
  flatKeysBody: {
    id: 'configuration.profiles.flatKeysBody',
    defaultMessage:
      'This file uses the classification layout from v0.6.12 or earlier ({keys}). Each setting is moved into the model call that uses it when the profile is created, and behaves as before. Download the profile afterwards to get a file in the current layout.',
    description:
      'Note in the Create New Profile dialog for a file in the earlier classification layout. {keys} lists the earlier setting names, comma-separated; keep them as they are.',
  },
  flatKeysBodyPageLimit: {
    id: 'configuration.profiles.flatKeysBodyPageLimit',
    defaultMessage:
      'This file uses the classification layout from v0.6.12 or earlier ({keys}). Each setting is moved into the model call that uses it when the profile is created, and behaves as before with one exception: its page limit is combined with boundary detection, so it is converted to one section per document, and a short packet holding several sections becomes one section. Download the profile afterwards to get a file in the current layout.',
    description:
      'Note in the Create New Profile dialog for a file in the earlier classification layout whose page limit changes meaning. {keys} lists the earlier setting names, comma-separated; keep them as they are.',
  },
  sectionSplittingHeader: {
    id: 'configuration.profiles.sectionSplittingHeader',
    defaultMessage: 'Section splitting value will be rejected',
    description: 'Header of the warning, in the Create New Profile dialog, that the file sets an unknown section splitting value.',
  },
  sectionSplittingBody: {
    id: 'configuration.profiles.sectionSplittingBody',
    defaultMessage:
      'This file sets section splitting to "{value}", which is not one of {values}. Saving it will be refused, because the value decides whether section boundaries are detected at all and choosing one for you would change where sections start. Correct it in the file, or clear it to use {fallback}.',
    description:
      'Warning in the Create New Profile dialog. {value} is the unknown value in the file, {values} the accepted values comma-separated, {fallback} the default value; keep the values as they are.',
  },
  nameLabel: {
    id: 'configuration.profiles.nameLabel',
    defaultMessage: 'Profile Name',
    description: 'Label of the name field of the Create New Profile dialog.',
  },
  namePlaceholder: {
    id: 'configuration.profiles.namePlaceholder',
    defaultMessage: 'Profile name',
    description: 'Placeholder of the name field of the Create New Profile dialog.',
  },
  nameTooLong: {
    id: 'configuration.profiles.nameTooLong',
    defaultMessage: 'Version name cannot exceed 50 characters',
    description: 'Error under the profile name field when the name is longer than 50 characters.',
  },
  nameInvalid: {
    id: 'configuration.profiles.nameInvalid',
    defaultMessage: 'Version name can only contain letters, numbers, periods, hyphens, and underscores',
    description: 'Error under the profile name field when the name holds a character that is not allowed.',
  },
  descriptionLabel: {
    id: 'configuration.profiles.descriptionLabel',
    defaultMessage: 'Description (Optional)',
    description: 'Label of the optional description field of the Create New Profile dialog.',
  },
  descriptionPlaceholder: {
    id: 'configuration.profiles.descriptionPlaceholder',
    defaultMessage: 'Optional description',
    description: 'Placeholder of the description field of the Create New Profile dialog.',
  },
  descriptionTooLong: {
    id: 'configuration.profiles.descriptionTooLong',
    defaultMessage: 'Description cannot exceed 200 characters',
    description: 'Error under the description field when it is longer than 200 characters.',
  },
  createFailed: {
    id: 'configuration.profiles.createFailed',
    defaultMessage: 'Failed to create version from import',
    description: 'Error in the Create New Profile dialog when the profile could not be created and the server gave no reason.',
  },
  invalidFile: {
    id: 'configuration.profiles.invalidFile',
    defaultMessage: 'Invalid configuration file format',
    description: 'Import error when the chosen file is not a configuration object.',
  },
  invalidFormat: {
    id: 'configuration.profiles.invalidFormat',
    defaultMessage: 'Invalid configuration format',
    description: 'Import error when the chosen library configuration is not a configuration object.',
  },
  importFailed: {
    id: 'configuration.profiles.importFailed',
    defaultMessage: 'Import failed: {message}',
    description: 'Import error when the configuration could not be read. {message} is what went wrong.',
  },
  patternNotConfigured: {
    id: 'configuration.profiles.patternNotConfigured',
    defaultMessage: 'Pattern not configured in settings',
    description: 'Import error when the stack does not say which processing pattern it runs, so the library cannot be browsed.',
  },
  libraryLoadFailed: {
    id: 'configuration.profiles.libraryLoadFailed',
    defaultMessage: 'Failed to load library: {message}',
    description: 'Import error when the configuration library could not be listed. {message} is what went wrong.',
  },
  libraryFileMissing: {
    id: 'configuration.profiles.libraryFileMissing',
    defaultMessage: 'Failed to load configuration file: {path}',
    description: 'Import error when a library configuration file could not be read. {path} is the file path in the library.',
  },
});

/** Allowed profile name characters; the server checks the same. */
const PROFILE_NAME_PATTERN = /^[a-zA-Z0-9._-]+$/;
const MAX_PROFILE_NAME_LENGTH = 50;
const MAX_DESCRIPTION_LENGTH = 200;
/** Lets the backend settle after a write before the list is read again. */
const SETTLE_MS = 500;

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface SchemaProperty {
  type?: string;
  properties?: Record<string, SchemaProperty>;
  items?: SchemaProperty;
}

interface ConfigSchema {
  properties?: Record<string, SchemaProperty>;
  [key: string]: unknown;
}

interface LibraryConfigItem {
  name: string;
  description?: string;
  readme?: string;
  config?: Record<string, unknown>;
  hasReadme?: boolean;
  path?: string;
  configFileType?: string;
  [key: string]: unknown;
}

/** Turns "true"/"false" strings into booleans where the schema says boolean (the same as use-configuration). */
const normalizeBooleans = (
  obj: Record<string, unknown> | null | undefined,
  schema: ConfigSchema | null | undefined,
): Record<string, unknown> | null | undefined => {
  if (!obj || !schema) return obj;

  const normalizeValue = (value: unknown, propertySchema: SchemaProperty | undefined): unknown => {
    if (propertySchema?.type === 'boolean') {
      if (typeof value === 'string') {
        if (value.toLowerCase() === 'true') return true;
        if (value.toLowerCase() === 'false') return false;
      }
      return value;
    }
    if (value && typeof value === 'object' && !Array.isArray(value) && propertySchema?.properties) {
      const normalized: Record<string, unknown> = { ...(value as Record<string, unknown>) };
      const props = propertySchema.properties;
      Object.keys(normalized).forEach((key) => {
        if (props[key]) normalized[key] = normalizeValue(normalized[key], props[key]);
      });
      return normalized;
    }
    if (Array.isArray(value) && propertySchema?.items) {
      return value.map((item) => normalizeValue(item, propertySchema.items));
    }
    return value;
  };

  const normalized = { ...obj };
  if (schema.properties) {
    const schemaProps = schema.properties;
    Object.keys(normalized).forEach((key) => {
      if (schemaProps[key]) normalized[key] = normalizeValue(normalized[key], schemaProps[key]);
    });
  }
  return normalized;
};

/** A profile's configuration as the editor shows it: Default merged with Custom (the same as use-configuration's fetch). */
const mergedConfigOf = (raw: Record<string, unknown>): Record<string, unknown> => {
  let schemaObj = typeof raw.schema === 'string' ? parseConfigurationData(raw.schema) : raw.schema;
  if (schemaObj && (schemaObj as Record<string, unknown>).Schema) schemaObj = (schemaObj as Record<string, unknown>).Schema;
  const defaultObj = typeof raw.default === 'string' ? parseConfigurationData(raw.default) : raw.default;
  let customObj: unknown = raw.custom;
  if (typeof raw.custom === 'string' && raw.custom) customObj = parseConfigurationData(raw.custom);
  else if (!raw.custom) customObj = {};
  const normalizedDefault = normalizeBooleans(defaultObj as Record<string, unknown>, schemaObj as ConfigSchema);
  const normalizedCustom = normalizeBooleans(customObj as Record<string, unknown>, schemaObj as ConfigSchema);
  return deepMerge(normalizedDefault ?? {}, normalizedCustom ?? {}) as Record<string, unknown>;
};

/** The library directory for the stack's processing pattern. */
const getPatternDirectory = (idpPattern: string | undefined): string | null => {
  if (!idpPattern) return null;
  if (idpPattern.toLowerCase().includes('unified')) return 'unified';
  // A pattern number from a value such as "Pattern2 - Description".
  const match = idpPattern.match(/Pattern(\d+)/i);
  return match ? `pattern-${match[1]}` : null;
};

/** Whether an imported configuration uses the legacy format (class attributes as a list). */
const isLegacyFormat = (config: Record<string, unknown>): boolean => {
  if (!config || !Array.isArray(config.classes) || config.classes.length === 0) return false;
  const firstClass = config.classes[0] as Record<string, unknown>;
  return Boolean(firstClass.attributes) && Array.isArray(firstClass.attributes);
};

const ConfigurationProfilesPage = (): React.JSX.Element => {
  const intl = useIntl();
  const navigate = useNavigate();
  const { search } = useLocation();
  const {
    versions,
    loading: versionsLoading,
    loaded: versionsLoaded,
    error: versionsError,
    fetchVersions,
    fetchVersion,
    setActiveVersion,
    deleteVersion,
    saveAsNewVersion,
  } = useConfigurationVersions();
  const { isAdmin, canWrite, canDeleteConfig, allowedConfigVersions, loading: roleLoading } = useUserRole();
  // Who may create a profile: an Admin, or an Author within their scope (#2366).
  const createAbility = useProfileCreateAbility();
  const { setSuccessMessage } = useAppContext();
  const { listConfigurations, getFile } = useConfigurationLibrary();
  const { settings } = useSettingsContext();

  const [selectedVersionsForCompare, setSelectedVersionsForCompare] = useState<string[]>([]);
  // Configuration Profile whose revision history is open, or null.
  const [historyProfile, setHistoryProfile] = useState<string | null>(null);
  const [showCreateProfileModal, setShowCreateProfileModal] = useState(false);
  const [showCompareModal, setShowCompareModal] = useState(false);
  const [compareData, setCompareData] = useState<{ versions: string[]; configs: Record<string, Record<string, unknown>> } | null>(null);
  // The BDA profile waiting for its activation to be confirmed.
  const [activateTarget, setActivateTarget] = useState<string | null>(null);
  // The Blueprint service the profile being activated selects, named in its dialog.
  const [activateTargetService, setActivateTargetService] = useState<BlueprintService | undefined>(undefined);
  const [activating, setActivating] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  // An activation or delete the server failed or refused, shown above the list.
  const [actionError, setActionError] = useState<{ header: string; message: string } | null>(null);

  // Import as a new profile.
  const [showImportSourceModal, setShowImportSourceModal] = useState(false);
  const [showLibraryBrowserModal, setShowLibraryBrowserModal] = useState(false);
  const [showReadmeModal, setShowReadmeModal] = useState(false);
  const [libraryConfigs, setLibraryConfigs] = useState<LibraryConfigItem[]>([]);
  const [selectedLibraryConfig, setSelectedLibraryConfig] = useState<LibraryConfigItem | null>(null);
  const [readmeContent, setReadmeContent] = useState('');
  const [libraryLoading, setLibraryLoading] = useState(false);
  const [pendingImportConfig, setPendingImportConfig] = useState<Record<string, unknown> | null>(null);
  const [pendingImportName, setPendingImportName] = useState<string | null>(null);
  const [importedConfig, setImportedConfig] = useState<Record<string, unknown> | null>(null);
  const [newVersionName, setNewVersionName] = useState('');
  const [newVersionDescription, setNewVersionDescription] = useState('');
  const [importError, setImportError] = useState<string | null>(null);

  const openingProfile = useMemo(
    () =>
      chooseOpeningProfile(
        { versions, loaded: versionsLoaded, loading: versionsLoading, error: versionsError },
        { allowedConfigVersions, loading: roleLoading },
      ),
    [versions, versionsLoaded, versionsLoading, versionsError, allowedConfigVersions, roleLoading],
  );
  const activeVersionName = openingProfile.status === 'ready' ? openingProfile.versionName : null;

  // An earlier link that named a tab or a class but no profile meant the profile open
  // then, which was the active one: open its page on that tab.
  useEffect(() => {
    const params = new URLSearchParams(search);
    const tab = params.get('tab') ?? undefined;
    const highlight = params.get('highlight') ?? undefined;
    // Wait for the list: before it answers, an unscoped caller's opening profile is only "default".
    if ((tab || highlight) && versionsLoaded && activeVersionName) {
      void navigate(configurationProfilePath(activeVersionName, { tab, highlight }), { replace: true });
    }
  }, [search, versionsLoaded, activeVersionName, navigate]);

  // Derived once: the import dialog's warning condition and the value it shows must be
  // the same answer, which two calls in one render cannot guarantee.
  const unknownSectionSplitting = unknownSectionSplittingIn(importedConfig);
  const flatKeys = flatClassificationKeysIn(importedConfig);
  const nameError = !newVersionName
    ? ''
    : newVersionName.length > MAX_PROFILE_NAME_LENGTH
      ? intl.formatMessage(messages.nameTooLong)
      : !PROFILE_NAME_PATTERN.test(newVersionName)
        ? intl.formatMessage(messages.nameInvalid)
        : '';
  const descriptionTooLong = newVersionDescription.length > MAX_DESCRIPTION_LENGTH;

  const openProfile = (versionName: string): void => {
    void navigate(configurationProfilePath(versionName));
  };

  const handleVersionSelectForCompare = (versionName: string, selected: boolean): void => {
    setSelectedVersionsForCompare((prev) => (selected ? [...prev, versionName] : prev.filter((v) => v !== versionName)));
  };

  const handleCompareVersions = async (): Promise<void> => {
    if (selectedVersionsForCompare.length < 2) return;
    try {
      const configs = await Promise.all(
        selectedVersionsForCompare.map(async (versionName) => mergedConfigOf(await fetchVersion(versionName))),
      );
      setCompareData({
        versions: selectedVersionsForCompare,
        configs: Object.fromEntries(selectedVersionsForCompare.map((name, index) => [name, configs[index]])),
      });
      setShowCompareModal(true);
    } catch (err) {
      logger.error('Failed to fetch configurations for comparison:', err);
    }
  };

  const performActivateVersion = async (versionName: string): Promise<void> => {
    setActionError(null);
    try {
      await setActiveVersion(versionName);
    } catch (err) {
      logger.error('Failed to activate version:', err);
      setActionError({
        header: intl.formatMessage(messages.activateErrorHeader),
        message: describeApiError(err, messages.activateAction, intl),
      });
    }
  };

  // A Blueprint-mode profile is synced to its blueprint project before it is activated,
  // after the user confirms.
  const handleActivateVersion = async (versionName: string): Promise<void> => {
    if (!versionName) return;
    let targetConfig: Record<string, unknown> | null = null;
    try {
      // The profile's own Blueprint-mode flag, not its project ARN, which can be left from an earlier sync.
      targetConfig = mergedConfigOf(await fetchVersion(versionName));
    } catch (err) {
      logger.error('Failed to fetch target version config:', err);
    }
    if (usesAwsBlueprints(targetConfig)) {
      setActivateTargetService(blueprintService(targetConfig));
      setActivateTarget(versionName);
      return;
    }
    await performActivateVersion(versionName);
  };

  const performSyncThenActivate = async (versionName: string): Promise<void> => {
    setActivating(true);
    setSyncError(null);
    try {
      const response = await requestBdaSync({ versionName, direction: 'idp_to_bda', syncMode: 'replace' });
      if (!response?.success) {
        setSyncError(
          describeServerText(String(response?.error?.message || response?.message || intl.formatMessage(messages.syncFailedGeneric)), intl),
        );
      } else if (response.error?.type === 'PARTIAL_SYNC_ERROR') {
        setSyncError(response.error.message ? describeServerText(response.error.message, intl) : null);
      }
    } catch (err) {
      logger.error('Sync error:', err);
      setSyncError(describeApiError(err, messages.syncAction, intl));
    }
    // As before the split: the profile is activated even when its sync reported a problem, which is shown above.
    await performActivateVersion(versionName);
    setActivating(false);
  };

  const handleDeleteVersions = async (versionNames: string[]): Promise<void> => {
    setActionError(null);
    try {
      for (const versionName of versionNames) {
        await deleteVersion(versionName, true); // one refresh after all of them
      }
      await fetchVersions();
      setSelectedVersionsForCompare([]);
    } catch (err) {
      logger.error('Failed to delete versions:', err);
      setActionError({
        header: intl.formatMessage(messages.deleteErrorHeader),
        message: describeApiError(err, messages.deleteAction, intl),
      });
      // The profiles deleted before the failure are gone: show the list as it is now.
      await fetchVersions();
    }
  };

  const closeCreateFromImport = (): void => {
    setImportedConfig(null);
    setNewVersionName('');
    setNewVersionDescription('');
  };

  // A configuration read from a file or the library: legacy ones are confirmed for migration first.
  const acceptImported = (config: unknown, baseName: string): void => {
    if (!config || typeof config !== 'object') {
      setImportError(intl.formatMessage(messages.invalidFormat));
      return;
    }
    if (isLegacyFormat(config as Record<string, unknown>)) {
      setPendingImportConfig(config as Record<string, unknown>);
      setPendingImportName(baseName);
      return;
    }
    setImportedConfig(config as Record<string, unknown>);
    setNewVersionName(baseName);
    setNewVersionDescription('');
  };

  const handleCreateVersionFromImport = async (): Promise<void> => {
    if (!importedConfig) return;
    const versionName = newVersionName.trim();
    try {
      const result = await saveAsNewVersion(importedConfig, versionName, newVersionDescription.trim());
      if (!result.success) {
        setImportError(result.error || intl.formatMessage(messages.createFailed));
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, SETTLE_MS));
      closeCreateFromImport();
      setShowImportSourceModal(false);
      // Creating a profile is how you start editing it.
      openProfile(versionName);
    } catch (err) {
      logger.error('Create version error:', err);
    }
  };

  const handleImportFile = (event: React.ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = (e) => {
      try {
        setImportError(null);
        const content = e.target?.result as string;
        const config = file.name.endsWith('.yaml') || file.name.endsWith('.yml') ? yaml.load(content) : JSON.parse(content);
        if (config && typeof config === 'object') acceptImported(config, file.name.replace(/\.(json|yaml|yml)$/, ''));
        else setImportError(intl.formatMessage(messages.invalidFile));
      } catch (err) {
        setImportError(intl.formatMessage(messages.importFailed, { message: getErrorMessage(err, intl) }));
      }
    };
    reader.readAsText(file);
    // Clear the input so the same file can be imported again.
    event.target.value = '';
  };

  const handleMigrationConfirm = (): void => {
    if (!pendingImportConfig || pendingImportName === null) return;
    setImportedConfig(pendingImportConfig);
    setNewVersionName(pendingImportName);
    setNewVersionDescription(intl.formatMessage(messages.migrationDescription));
    setPendingImportConfig(null);
    setPendingImportName(null);
  };

  const handleMigrationCancel = (): void => {
    setPendingImportConfig(null);
    setPendingImportName(null);
  };

  const handleLibraryImport = async (): Promise<void> => {
    setLibraryLoading(true);
    try {
      const patternDir = getPatternDirectory(settings?.IDPPattern as string | undefined);
      if (!patternDir) {
        setImportError(intl.formatMessage(messages.patternNotConfigured));
        return;
      }
      setLibraryConfigs((await listConfigurations(patternDir)) as LibraryConfigItem[]);
      setShowImportSourceModal(false);
      setShowLibraryBrowserModal(true);
    } catch (err) {
      setImportError(intl.formatMessage(messages.libraryLoadFailed, { message: getErrorMessage(err, intl) }));
    } finally {
      setLibraryLoading(false);
    }
  };

  const importFromLibrary = async (config: LibraryConfigItem): Promise<void> => {
    setShowReadmeModal(false);
    setShowLibraryBrowserModal(false);
    try {
      const patternDir = getPatternDirectory(settings?.IDPPattern as string | undefined);
      if (!patternDir) {
        setImportError(intl.formatMessage(messages.patternNotConfigured));
        return;
      }
      const fileName = config.configFileType === 'json' ? 'config.json' : 'config.yaml';
      const file = await getFile(patternDir, config.name, fileName);
      if (!file) {
        setImportError(intl.formatMessage(messages.libraryFileMissing, { path: `${patternDir}/${config.name}/${fileName}` }));
        return;
      }
      const parsed = fileName.endsWith('.json') ? JSON.parse(file.content) : yaml.load(file.content);
      acceptImported(parsed, config.name.split('/').pop() ?? config.name);
    } catch (err) {
      setImportError(intl.formatMessage(messages.importFailed, { message: getErrorMessage(err, intl) }));
    }
  };

  const handleSelectLibraryConfig = async (config: LibraryConfigItem): Promise<void> => {
    setSelectedLibraryConfig(config);
    if (config.hasReadme) {
      const patternDir = getPatternDirectory(settings?.IDPPattern as string | undefined);
      if (!patternDir) return;
      const file = await getFile(patternDir, config.name, 'README.md');
      if (file) {
        setReadmeContent(file.content);
        setShowLibraryBrowserModal(false);
        setShowReadmeModal(true);
        return;
      }
    }
    await importFromLibrary(config);
  };

  if (openingProfile.status === 'none') {
    return (
      <Container header={<Header variant="h1">{intl.formatMessage(messages.header)}</Header>}>
        <NoConfigProfilesInScopeAlert />
      </Container>
    );
  }

  if (openingProfile.status === 'error') {
    return (
      <Container header={<Header variant="h1">{intl.formatMessage(messages.header)}</Header>}>
        <Alert type="error" header={intl.formatMessage(messages.loadErrorHeader)}>
          <SpaceBetween size="s">
            <div>{openingProfile.message}</div>
            <Box>
              <Button variant="primary" onClick={() => fetchVersions()}>
                <FormattedMessage {...messages.retry} />
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  const pattern = (settings?.IDPPattern as string) || intl.formatMessage(messages.libraryPatternFallback);

  return (
    <SpaceBetween size="s">
      {syncError && (
        <Alert type="error" dismissible onDismiss={() => setSyncError(null)} header={intl.formatMessage(messages.syncErrorHeader)}>
          {syncError}
        </Alert>
      )}
      {importError && !importedConfig && (
        <Alert type="error" dismissible onDismiss={() => setImportError(null)} header={intl.formatMessage(messages.importErrorHeader)}>
          {importError}
        </Alert>
      )}
      {actionError && (
        <Alert type="error" dismissible onDismiss={() => setActionError(null)} header={actionError.header}>
          {actionError.message}
        </Alert>
      )}

      <ConfigurationVersionsTable
        versions={versions}
        loading={versionsLoading}
        selectedVersionsForCompare={selectedVersionsForCompare}
        onVersionSelectForCompare={handleVersionSelectForCompare}
        onCompareVersions={handleCompareVersions}
        // Activating (and the BDA sync before it) is Admin or Author, deleting Admin only,
        // as the API admits them: a role refused one is not offered it.
        onActivateVersion={canWrite ? handleActivateVersion : undefined}
        onDeleteVersions={canDeleteConfig ? handleDeleteVersions : undefined}
        onImportAsNewVersion={() => {
          setImportError(null);
          setShowImportSourceModal(true);
        }}
        onCreateProfile={createAbility.offered ? () => setShowCreateProfileModal(true) : undefined}
        createProfileDisabledReason={createAbility.enabled ? undefined : createAbility.disabledReason}
        onShowHistory={(profileName) => setHistoryProfile(profileName)}
        isAdmin={isAdmin}
        canActivate={canWrite}
        canDelete={canDeleteConfig}
      />
      <input id="import-file" type="file" accept=".json,.yaml,.yml" style={{ display: 'none' }} onChange={handleImportFile} />

      {/* Create a profile as a copy of another: the single checked row, else the active profile. */}
      <CreateConfigProfileModal
        visible={showCreateProfileModal}
        onDismiss={() => setShowCreateProfileModal(false)}
        defaultSourceVersion={selectedVersionsForCompare.length === 1 ? selectedVersionsForCompare[0] : activeVersionName}
        onCreated={async (versionName, warnings) => {
          setShowCreateProfileModal(false);
          // Replaces the save's own message, so its warnings are repeated here.
          setSuccessMessage(
            [intl.formatMessage(messages.created, { profile: versionName }), ...warnings.map((w) => describeServerText(w, intl))].join(' '),
          );
          await fetchVersions();
          // Creating a profile is how you start editing it.
          openProfile(versionName);
        }}
      />

      {historyProfile && (
        <ConfigRevisionHistoryPanel
          profileName={historyProfile}
          adminOnly={historyProfile === 'default' || versions.find((v) => v.versionName === historyProfile)?.managed === true}
          visible={historyProfile !== null}
          onDismiss={() => setHistoryProfile(null)}
          // The restored configuration is now the profile's current one, so the revision counters moved.
          onRestored={() => fetchVersions()}
        />
      )}

      {canWrite && (
        <BdaSyncConfirmModal
          visible={activateTarget !== null}
          purpose="activate"
          profileName={activateTarget}
          service={activateTargetService}
          loading={activating}
          onDismiss={() => setActivateTarget(null)}
          onConfirm={() => {
            const target = activateTarget;
            setActivateTarget(null);
            if (target) void performSyncThenActivate(target);
          }}
        />
      )}

      <ResizableModal
        visible={showCompareModal}
        onDismiss={() => setShowCompareModal(false)}
        header={intl.formatMessage(messages.compareHeader)}
        footer={
          <Box float="right">
            <Button onClick={() => setShowCompareModal(false)}>
              <FormattedMessage {...messages.close} />
            </Button>
          </Box>
        }
      >
        {showCompareModal && compareData && <ConfigurationComparison versions={compareData.versions} configs={compareData.configs} />}
      </ResizableModal>

      <Modal
        visible={showImportSourceModal}
        onDismiss={() => {
          setImportError(null);
          setShowImportSourceModal(false);
        }}
        header={intl.formatMessage(messages.importSourceHeader)}
        footer={
          <Box float="right">
            <Button variant="link" onClick={() => setShowImportSourceModal(false)}>
              <FormattedMessage {...messages.cancel} />
            </Button>
          </Box>
        }
      >
        <SpaceBetween size="l">
          <Button variant="primary" onClick={() => document.getElementById('import-file')?.click()} iconName="upload" fullWidth>
            <FormattedMessage {...messages.importFromFile} />
          </Button>
          <Button variant="normal" onClick={handleLibraryImport} iconName="folder" fullWidth loading={libraryLoading}>
            <FormattedMessage {...messages.importFromLibrary} />
          </Button>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showLibraryBrowserModal}
        onDismiss={() => setShowLibraryBrowserModal(false)}
        header={intl.formatMessage(messages.libraryHeader, { pattern })}
        size="large"
        footer={
          <Box float="right">
            <Button variant="link" onClick={() => setShowLibraryBrowserModal(false)}>
              <FormattedMessage {...messages.cancel} />
            </Button>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {libraryConfigs.length === 0 && (
            <Alert type="info">
              <FormattedMessage {...messages.libraryEmpty} values={{ pattern: (settings?.IDPPattern as string) ?? '' }} />
            </Alert>
          )}
          {libraryConfigs.map((config) => (
            <Container key={config.name}>
              <SpaceBetween size="xs">
                <Box fontSize="heading-m" fontWeight="bold">
                  {config.name}
                </Box>
                <SpaceBetween size="xs" direction="horizontal">
                  <Box fontSize="body-s" color="text-body-secondary">
                    <FormattedMessage {...messages.libraryFormat} values={{ format: config.configFileType?.toUpperCase() || 'YAML' }} />
                  </Box>
                  {config.hasReadme && (
                    <Box fontSize="body-s" color="text-status-info">
                      <Icon name="file" /> <FormattedMessage {...messages.libraryReadme} />
                    </Box>
                  )}
                </SpaceBetween>
                <Box float="right">
                  <Button variant="primary" onClick={() => handleSelectLibraryConfig(config)}>
                    <FormattedMessage {...messages.librarySelect} />
                  </Button>
                </Box>
              </SpaceBetween>
            </Container>
          ))}
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showReadmeModal}
        onDismiss={() => setShowReadmeModal(false)}
        header={intl.formatMessage(messages.readmeHeader, { name: selectedLibraryConfig?.name ?? '' })}
        size="large"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="link"
                onClick={() => {
                  setShowReadmeModal(false);
                  setShowLibraryBrowserModal(true);
                }}
              >
                <FormattedMessage {...messages.readmeBack} />
              </Button>
              <Button
                variant="primary"
                onClick={() => {
                  if (selectedLibraryConfig) void importFromLibrary(selectedLibraryConfig);
                }}
              >
                <FormattedMessage {...messages.readmeImport} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Box padding="l">
          <SafeMarkdown rawHtml={false}>{readmeContent}</SafeMarkdown>
        </Box>
      </Modal>

      <Modal
        visible={pendingImportConfig !== null}
        onDismiss={handleMigrationCancel}
        header={intl.formatMessage(messages.migrationHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={handleMigrationCancel}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={handleMigrationConfirm}>
                <FormattedMessage {...messages.migrationConfirm} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="m">
          <Box variant="span">
            <FormattedMessage {...messages.migrationIntro} />
          </Box>
          <Alert type="info" header={intl.formatMessage(messages.migrationWhatHeader)}>
            <ul>
              <li>
                <FormattedMessage {...messages.migrationConverted} />
              </li>
              <li>
                <FormattedMessage {...messages.migrationPreserved} />
              </li>
              <li>
                <FormattedMessage {...messages.migrationSaved} />
              </li>
              <li>
                <FormattedMessage {...messages.migrationReview} />
              </li>
            </ul>
          </Alert>
          <Box variant="span">
            <FormattedMessage {...messages.migrationProceedHint} values={{ strong }} />
          </Box>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={importedConfig !== null}
        onDismiss={closeCreateFromImport}
        header={intl.formatMessage(messages.createHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={closeCreateFromImport}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button
                variant="primary"
                onClick={handleCreateVersionFromImport}
                disabled={!newVersionName.trim() || !!nameError || descriptionTooLong}
              >
                <FormattedMessage {...messages.createConfirm} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {importError && (
            <Alert type="error" dismissible onDismiss={() => setImportError(null)} header={intl.formatMessage(messages.importErrorHeader)}>
              {importError}
            </Alert>
          )}
          <Alert type="success" header={intl.formatMessage(messages.loadedHeader)}>
            <FormattedMessage {...messages.loadedBody} />
          </Alert>
          {flatKeys.length > 0 && (
            <Alert type="info" header={intl.formatMessage(messages.flatKeysHeader)}>
              <FormattedMessage
                {...(pageLimitBecomesOneDocument(importedConfig) ? messages.flatKeysBodyPageLimit : messages.flatKeysBody)}
                values={{ keys: flatKeys.join(', ') }}
              />
            </Alert>
          )}
          {unknownSectionSplitting !== null && (
            <Alert type="warning" header={intl.formatMessage(messages.sectionSplittingHeader)}>
              <FormattedMessage
                {...messages.sectionSplittingBody}
                values={{
                  value: unknownSectionSplitting,
                  values: SECTION_SPLITTING_VALUES.join(', '),
                  fallback: DEFAULT_SECTION_SPLITTING,
                }}
              />
            </Alert>
          )}
          <FormField label={intl.formatMessage(messages.nameLabel)} errorText={nameError}>
            <Input
              value={newVersionName}
              onChange={({ detail }) => setNewVersionName(detail.value)}
              placeholder={intl.formatMessage(messages.namePlaceholder)}
              invalid={!!nameError}
            />
          </FormField>
          <FormField
            label={intl.formatMessage(messages.descriptionLabel)}
            errorText={descriptionTooLong ? intl.formatMessage(messages.descriptionTooLong) : ''}
          >
            <Input
              value={newVersionDescription}
              onChange={({ detail }) => setNewVersionDescription(detail.value)}
              placeholder={intl.formatMessage(messages.descriptionPlaceholder)}
              invalid={descriptionTooLong}
            />
          </FormField>
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
};

export default ConfigurationProfilesPage;
