// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  ButtonDropdown,
  Alert,
  Spinner,
  Form,
  Modal,
  FormField,
  Input,
  RadioGroup,
  Badge,
} from '@cloudscape-design/components';
import Editor, { type OnMount } from '@monaco-editor/react';

import yaml from 'js-yaml';
import { useLocation, useNavigate, useParams } from 'react-router';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { ConsoleLogger } from 'aws-amplify/utils';
import useConfiguration from '../../hooks/use-configuration';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import useUserRole from '../../hooks/use-user-role';
import { useProfileCreateAbility } from '../common/profileCreateScope';
import useUnsavedChangesGuard from '../../hooks/use-unsaved-changes-guard';
import useAppContext from '../../contexts/app';
import ConfigBuilder from './ConfigBuilder';
import { routingRefusal } from '../config-routing/routing-types';
import PromptPreview from './PromptPreview';
import ConfigRevisionHistoryPanel from './ConfigRevisionHistoryPanel';
import BdaSyncConfirmModal, {
  projectArnInvalid,
  projectArnPlaceholder,
  requestBdaSync,
  type BdaSyncDirection,
} from './BdaSyncConfirmModal';
import { blueprintService, blueprintServiceName, usesAwsBlueprints } from '../../utils/blueprint-mode';
import UnrecordedChangesAlert from '../common/UnrecordedChangesAlert';
import ViewModeDropdown, { type ViewMode } from '../common/ViewModeDropdown';
import useConfigProfileRevisions from '../../hooks/use-config-profile-revisions';
import { deepMerge } from '../../utils/configUtils';
import { useFormatters } from '../../i18n/format';
import { CONFIGURATION_PATH, configurationProfilePath } from '../../routes/constants';
import { describeApiError } from '../../hooks/utils/graphql-error';

/** The `?tab=` value of the former Prompt Preview tab, kept so old links open the dialog. */
const PROMPT_PREVIEW_TAB_PARAM = 'prompt-preview';
/** The views of the profile's view switch; the first is the default. */
const VIEW_MODES: readonly ViewMode[] = ['form', 'json', 'yaml'];

const logger = new ConsoleLogger('ConfigurationLayout');

const messages = defineMessages<{
  previewPrompts: NoMessageValues;
  previewPromptsDisabledReason: NoMessageValues;
  previewPromptsClose: NoMessageValues;
  policySchemaError: { readonly path: string; readonly message: string };
  unsavedChanges: NoMessageValues;
  profileHeader: { readonly profile: string };
  notFoundHeader: NoMessageValues;
  notFoundBody: { readonly profile: string };
  backToProfiles: NoMessageValues;
  syncAction: NoMessageValues;
}>({
  syncAction: {
    id: 'configuration.layout.syncAction',
    defaultMessage: "sync this profile's blueprints",
    description:
      'Infinitive verb phrase completing "Failed to …" or "You do not have permission to …", when Sync blueprints from project or Sync blueprints to project on a configuration profile failed.',
  },
  unsavedChanges: {
    id: 'configuration.layout.unsavedChanges',
    defaultMessage: 'You have unsaved configuration changes. Are you sure you want to leave?',
    description:
      'Configuration page: text of the browser confirmation shown when a link, or the browser Back or Forward button, would leave the page with unsaved configuration changes.',
  },
  previewPrompts: {
    id: 'configuration.layout.previewPrompts',
    defaultMessage: 'Preview prompts',
    description:
      "Configuration page: label of the button that opens a dialog showing what each processing step's prompt includes, and the header of that dialog.",
  },
  previewPromptsDisabledReason: {
    id: 'configuration.layout.previewPromptsDisabledReason',
    defaultMessage: 'Open a configuration profile first',
    description:
      'Tooltip on the disabled "Preview prompts" button of the Configuration page, shown while no configuration profile is open.',
  },
  previewPromptsClose: {
    id: 'configuration.layout.previewPromptsClose',
    defaultMessage: 'Close',
    description: 'Button that closes the "Preview prompts" dialog of the Configuration page.',
  },
  policySchemaError: {
    id: 'configuration.layout.policySchemaError',
    defaultMessage: 'Policy Schema: {path} - {message}',
    description:
      'Configuration page: one validation error of the Policy Schema tab. {path} is where in the schema the error is and {message} what is wrong there.',
  },
  profileHeader: {
    id: 'configuration.layout.profileHeader',
    defaultMessage: 'Configuration: {profile}',
    description: "Header of a configuration profile's page when the profile cannot be shown. {profile} is the profile name.",
  },
  notFoundHeader: {
    id: 'configuration.layout.notFoundHeader',
    defaultMessage: 'Configuration profile not found',
    description: "Header of the error on a configuration profile's page when no profile of that name is in the user's scope.",
  },
  notFoundBody: {
    id: 'configuration.layout.notFoundBody',
    defaultMessage: 'There is no configuration profile named "{profile}" that you can open. It may have been deleted or renamed.',
    description:
      "Error on a configuration profile's page when the profile is missing or outside the user's scope. {profile} is the name in the link.",
  },
  backToProfiles: {
    id: 'configuration.layout.backToProfiles',
    defaultMessage: 'Go to Configuration Profiles',
    description: 'Button, on the error of a missing configuration profile, that opens the list of configuration profiles.',
  },
});

type Strong = { readonly strong: MessageTag };

/** The Blueprint-mode actions, banners and the Sync blueprints from project dialog. */
const blueprintMessages = defineMessages<{
  menuSyncFrom: NoMessageValues;
  menuSyncTo: NoMessageValues;
  syncedFrom: NoMessageValues;
  syncedTo: NoMessageValues;
  syncedBoth: NoMessageValues;
  syncSucceededHeader: NoMessageValues;
  syncErrorHeader: NoMessageValues;
  creatingHeader: NoMessageValues;
  creatingBody: { readonly service: string };
  linkedHeader: NoMessageValues;
  linkedNeedsSyncHeader: NoMessageValues;
  linkedProject: { readonly service: string };
  syncStatus: Strong & { readonly status: string };
  lastSynced: { readonly time: string };
  needsSyncBody: Strong;
  noProjectHeader: NoMessageValues;
  noProjectBody: Strong & { readonly service: string };
  fromHeader: NoMessageValues;
  fromCancel: NoMessageValues;
  fromConfirm: NoMessageValues;
  fromReplaceWarning: Strong;
  fromModeLabel: NoMessageValues;
  fromModeDescription: NoMessageValues;
  fromReplaceLabel: NoMessageValues;
  fromReplaceDescription: NoMessageValues;
  fromMergeLabel: NoMessageValues;
  fromMergeDescription: NoMessageValues;
  fromNoLinkedProject: { readonly service: string };
  fromLinkedProject: { readonly code: MessageTag; readonly arn: string };
  fromArnLabel: NoMessageValues;
  fromArnOptional: NoMessageValues;
  fromArnRequired: { readonly service: string };
}>({
  menuSyncFrom: {
    id: 'configuration.blueprints.menuSyncFrom',
    defaultMessage: 'Sync blueprints from project…',
    description:
      "Item of the Actions menu on a configuration profile in Blueprint mode: opens the dialog that imports the blueprints of the profile's blueprint project as document classes.",
  },
  menuSyncTo: {
    id: 'configuration.blueprints.menuSyncTo',
    defaultMessage: 'Sync blueprints to project…',
    description:
      "Item of the Actions menu on a configuration profile in Blueprint mode: opens the dialog that syncs the profile's document classes to the blueprints of its blueprint project.",
  },
  syncedFrom: {
    id: 'configuration.blueprints.syncedFrom',
    defaultMessage: 'Document classes have been synchronized from the blueprint project.',
    description: 'Success message after Sync blueprints from project, when the server gave no message of its own.',
  },
  syncedTo: {
    id: 'configuration.blueprints.syncedTo',
    defaultMessage: 'Document classes have been synchronized to the blueprint project.',
    description: 'Success message after Sync blueprints to project, when the server gave no message of its own.',
  },
  syncedBoth: {
    id: 'configuration.blueprints.syncedBoth',
    defaultMessage: 'Document classes have been synchronized in both directions.',
    description: 'Success message after a two-way blueprint sync, when the server gave no message of its own.',
  },
  syncSucceededHeader: {
    id: 'configuration.blueprints.syncSucceededHeader',
    defaultMessage: 'Blueprint sync completed successfully',
    description: "Header of the success banner after syncing a configuration profile's document classes with its blueprint project.",
  },
  syncErrorHeader: {
    id: 'configuration.blueprints.syncErrorHeader',
    defaultMessage: 'Blueprint sync error',
    description: "Header of the error banner when syncing a configuration profile's document classes with its blueprint project failed.",
  },
  creatingHeader: {
    id: 'configuration.blueprints.creatingHeader',
    defaultMessage: 'Blueprint project creation in progress',
    description: 'Header of the banner shown while a blueprint project is being created for the configuration profile.',
  },
  creatingBody: {
    id: 'configuration.blueprints.creatingBody',
    defaultMessage:
      'Creating a {service} project and syncing blueprints... This may take a few moments. The project ARN will appear once creation is complete.',
    description:
      'Body of the banner shown while a blueprint project is being created, beside a spinner. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  linkedHeader: {
    id: 'configuration.blueprints.linkedHeader',
    defaultMessage: 'Blueprint project linked',
    description: 'Header of the banner on a configuration profile in Blueprint mode that has a linked blueprint project.',
  },
  linkedNeedsSyncHeader: {
    id: 'configuration.blueprints.linkedNeedsSyncHeader',
    defaultMessage: 'Blueprint project linked — sync required',
    description:
      'Header of the banner on a configuration profile in Blueprint mode whose linked blueprint project may be out of sync with its document classes.',
  },
  linkedProject: {
    id: 'configuration.blueprints.linkedProject',
    defaultMessage: 'Blueprint project ({service}):',
    description:
      "Label before the ARN of the configuration profile's linked blueprint project, in the banner on a profile in Blueprint mode. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.",
  },
  syncStatus: {
    id: 'configuration.blueprints.syncStatus',
    defaultMessage: '— Status: <strong>{status}</strong>',
    description:
      "Follows the linked blueprint project's ARN in the banner: the project's sync status as the server records it, for example in-sync. <strong> marks it in bold.",
  },
  lastSynced: {
    id: 'configuration.blueprints.lastSynced',
    defaultMessage: '— Last synced: {time}',
    description: "Follows the linked blueprint project's ARN in the banner. {time} is the date and time of the last sync.",
  },
  needsSyncBody: {
    id: 'configuration.blueprints.needsSyncBody',
    defaultMessage:
      'Configuration and blueprint project may be out of sync. Use <strong>Sync blueprints to project</strong> to push your configuration classes as blueprints, or <strong>Sync blueprints from project</strong> to import existing project blueprints as configuration classes.',
    description:
      'Body of the banner on a configuration profile whose blueprint project may be out of sync. Each bold text names an item of the Actions menu.',
  },
  noProjectHeader: {
    id: 'configuration.blueprints.noProjectHeader',
    defaultMessage: 'Blueprint mode on — no project linked',
    description: 'Header of the warning on a configuration profile in Blueprint mode that has no linked blueprint project.',
  },
  noProjectBody: {
    id: 'configuration.blueprints.noProjectBody',
    defaultMessage:
      'Blueprint mode is on, with {service}, but no blueprint project is linked to this version. Use <strong>Sync blueprints to project</strong> to create or link a project, or <strong>Sync blueprints from project</strong> to import blueprints from an existing project.',
    description:
      'Body of the warning on a configuration profile in Blueprint mode that has no linked blueprint project. Each bold text names an item of the Actions menu. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  fromHeader: {
    id: 'configuration.blueprints.fromHeader',
    defaultMessage: 'Sync blueprints from project',
    description:
      "Header of the dialog that imports the blueprints of a blueprint project as the configuration profile's document classes, opened from the Actions menu item of the same name.",
  },
  fromCancel: {
    id: 'configuration.blueprints.fromCancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the Sync blueprints from project dialog without syncing.',
  },
  fromConfirm: {
    id: 'configuration.blueprints.fromConfirm',
    defaultMessage: 'Sync blueprints',
    description: "Button of the Sync blueprints from project dialog that imports the project's blueprints as document classes.",
  },
  fromReplaceWarning: {
    id: 'configuration.blueprints.fromReplaceWarning',
    defaultMessage:
      '<strong>Replace</strong> mode will remove all document classes in this configuration profile that are not in the blueprint project.',
    description: 'Warning in the Sync blueprints from project dialog while Replace is chosen. The bold text names that option.',
  },
  fromModeLabel: {
    id: 'configuration.blueprints.fromModeLabel',
    defaultMessage: 'Sync mode',
    description: 'Label of the choice, in the Sync blueprints from project dialog, between Replace and Merge.',
  },
  fromModeDescription: {
    id: 'configuration.blueprints.fromModeDescription',
    defaultMessage: 'Choose how blueprints are applied to your configuration profile.',
    description: 'Hint under the Sync mode choice in the Sync blueprints from project dialog.',
  },
  fromReplaceLabel: {
    id: 'configuration.blueprints.fromReplaceLabel',
    defaultMessage: 'Replace',
    description: 'Sync blueprints from project dialog: the sync mode that removes classes the project does not have.',
  },
  fromReplaceDescription: {
    id: 'configuration.blueprints.fromReplaceDescription',
    defaultMessage: 'Align configuration profile with the blueprint project. Classes not in the project will be removed.',
    description: 'Hint of the Replace sync mode in the Sync blueprints from project dialog.',
  },
  fromMergeLabel: {
    id: 'configuration.blueprints.fromMergeLabel',
    defaultMessage: 'Merge',
    description: 'Sync blueprints from project dialog: the sync mode that keeps the existing classes.',
  },
  fromMergeDescription: {
    id: 'configuration.blueprints.fromMergeDescription',
    defaultMessage: 'Import project blueprints into configuration profile. Existing classes will be kept.',
    description: 'Hint of the Merge sync mode in the Sync blueprints from project dialog.',
  },
  fromNoLinkedProject: {
    id: 'configuration.blueprints.fromNoLinkedProject',
    defaultMessage:
      'No blueprint project is currently linked to this configuration profile. Enter the ARN of the {service} project to import blueprints from. The project will be linked to this version for future syncs.',
    description:
      'Sync blueprints from project dialog, when the profile has no linked blueprint project. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  fromLinkedProject: {
    id: 'configuration.blueprints.fromLinkedProject',
    defaultMessage: 'Syncing from linked project: <code>{arn}</code>. You can enter a different ARN below to override.',
    description:
      'Sync blueprints from project dialog, when the profile has a linked blueprint project. {arn} is its ARN; <code> shows it in a code font.',
  },
  fromArnLabel: {
    id: 'configuration.blueprints.fromArnLabel',
    defaultMessage: 'Blueprint project ARN',
    description: 'Label of the field, in the Sync blueprints from project dialog, for the ARN of the blueprint project to sync from.',
  },
  fromArnOptional: {
    id: 'configuration.blueprints.fromArnOptional',
    defaultMessage: 'Optional — leave empty to use the linked project.',
    description: 'Hint under the Blueprint project ARN field when the profile has a linked blueprint project.',
  },
  fromArnRequired: {
    id: 'configuration.blueprints.fromArnRequired',
    defaultMessage: 'Enter the ARN of the {service} project to sync from.',
    description:
      'Hint under the Blueprint project ARN field when the profile has no linked blueprint project. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;
const inlineCode = (chunks: React.ReactNode[]): React.JSX.Element => (
  <Box variant="code" display="inline" fontSize="body-s">
    {chunks}
  </Box>
);

// Shown as the disabled-reason tooltip on actions that cannot run against the
// stack-managed `default` version (the user must first create an editable copy).
const STACK_MANAGED_DISABLED_REASON = 'This is the stack-managed default profile — use Save as Profile to create an editable copy.';

// One-line explanations shown on hover for the version Type/state badges.
const BADGE_TOOLTIPS = {
  managed: 'Stack-managed: shipped with the solution and overwritten on stack updates; not directly editable.',
  custom: 'Custom: a user-created version you can freely edit, save, and delete.',
  active: 'Active: the version used to process newly uploaded documents.',
};

// Utility function to check if two values are numerically equivalent
// Handles cases where 5 and 5.0, or "5" and 5 should be considered equal
const areNumericValuesEqual = (val1: unknown, val2: unknown): boolean => {
  // If both are numbers, direct comparison
  if (typeof val1 === 'number' && typeof val2 === 'number') {
    return val1 === val2;
  }

  // Try to parse both as numbers
  const num1 = typeof val1 === 'number' ? val1 : parseFloat(String(val1));
  const num2 = typeof val2 === 'number' ? val2 : parseFloat(String(val2));

  // Both must be valid numbers for numeric comparison
  if (!Number.isNaN(num1) && !Number.isNaN(num2)) {
    return num1 === num2;
  }

  return false;
};

// Check if a value could be interpreted as a number
const isNumericValue = (val: unknown): boolean => {
  if (typeof val === 'number') return true;
  if (typeof val === 'string' && val.trim() !== '') {
    return !Number.isNaN(parseFloat(val)) && isFinite(Number(val));
  }
  return false;
};

const ConfigurationLayout = (): React.JSX.Element => {
  const intl = useIntl();
  const { formatDateTime } = useFormatters();
  const navigate = useNavigate();
  const location = useLocation();
  // The profile this page edits, from its route (/documents/config/<profile>). The list
  // of profiles, and comparing, activating, importing, creating and deleting them, is
  // ConfigurationProfilesPage.
  const { profile: currentVersionName = '' } = useParams();
  // Set while this profile's revision history is open.
  const [historyProfile, setHistoryProfile] = useState<string | null>(null);

  const { versions, loaded: versionsLoaded, error: versionsError, fetchVersions, saveAsNewVersion } = useConfigurationVersions();

  // Get user role for permissions
  const { isAdmin, canWrite } = useUserRole();
  // Who may create a profile: an Admin, or an Author within their scope (#2366).
  const createAbility = useProfileCreateAbility();

  // App-wide success toast (sticky Flashbar region) so save confirmation is
  // visible even when the user is scrolled deep into a long config form (C1).
  const { setSuccessMessage } = useAppContext();

  // Version description state
  // Whether the open profile's configuration is the revision new documents run.
  // Re-checked whenever the profile list reports the open profile changed (a
  // save moves updatedAt and the revision counters), so the warning clears once
  // a save records a matching revision.
  const { profileMatchesPublished, loadRevisions: loadOpenProfileRevisions } = useConfigProfileRevisions();
  const currentVersion = versions.find((v) => v.versionName === currentVersionName);
  useEffect(() => {
    if (currentVersionName && currentVersion?.publishedRevision) loadOpenProfileRevisions(currentVersionName);
  }, [currentVersionName, currentVersion?.updatedAt, currentVersion?.publishedRevision, loadOpenProfileRevisions]);
  const [versionDescription, setVersionDescription] = useState(currentVersion?.description || '');

  // Update description when version changes
  useEffect(() => {
    setVersionDescription(currentVersion?.description || '');
    setExportFileName(currentVersionName || 'configuration'); // Update export filename when version changes
  }, [currentVersion?.description, currentVersionName]);

  // Handle URL query parameter for version selection
  // ConfigBuilder tab state - lifted up to preserve across refreshes
  const [configBuilderActiveTab, setConfigBuilderActiveTab] = useState('configuration');
  // Preview prompts: what each step's prompt includes, from the values in the editor.
  const [showPromptPreview, setShowPromptPreview] = useState(false);
  // Open the tab a `?tab=` link names. The prompt preview was a tab; a link that still
  // names it opens the Preview prompts dialog over Processing Settings.
  const openTabParam = (tab: string) => {
    if (tab === PROMPT_PREVIEW_TAB_PARAM) {
      setConfigBuilderActiveTab('configuration');
      setShowPromptPreview(true);
    } else {
      setConfigBuilderActiveTab(tab);
    }
  };

  // Open the tab, and highlight the class, that a `?tab=` / `?highlight=` link names,
  // also when the link changes while the page is open.
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    const tabParam = params.get('tab');
    setHighlightClassName(params.get('highlight'));
    if (tabParam) {
      openTabParam(tabParam);
      // Store in ref so the mergedConfig useEffect can respect it
      urlTabParamRef.current = tabParam;
    }
  }, [location.search]);

  const {
    schema,
    mergedConfig,
    defaultConfig,
    customConfig,
    policyRuleFindings,
    loading,
    refreshing,
    error,
    updateConfiguration,
    fetchConfiguration,
    isCustomized,
    resetToDefault,
  } = useConfiguration(currentVersionName || null); // Pass version to hook

  const [formValues, setFormValues] = useState<Record<string, unknown>>({});
  const [jsonContent, setJsonContent] = useState('');
  const [yamlContent, setYamlContent] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [validationErrors, setValidationErrors] = useState<{ message: string; path?: string }[]>([]);
  const [viewMode, setViewMode] = useState<ViewMode>('form');
  const [showResetModal, setShowResetModal] = useState(false);
  const [showSaveAsDefaultModal, setShowSaveAsDefaultModal] = useState(false);
  const [showSaveAsVersionModal, setShowSaveAsVersionModal] = useState(false);
  const [saveAsVersionName, setSaveAsVersionName] = useState('');
  const [saveAsVersionDescription, setSaveAsVersionDescription] = useState('');
  const [saveAsVersionError, setSaveAsVersionError] = useState<string | null>(null);
  const [showExportModal, setShowExportModal] = useState(false);
  const [exportFormat, setExportFormat] = useState('json');
  const [exportFileName, setExportFileName] = useState(currentVersionName || 'configuration');
  const [extractionSchema, setExtractionSchema] = useState<unknown[] | null>(null);
  const [ruleSchema, setRuleSchema] = useState<unknown[] | null>(null);
  const [highlightClassName, setHighlightClassName] = useState<string | null>(() => {
    const hash = window.location.hash;
    const params = new URLSearchParams(hash.split('?')[1] || '');
    return params.get('highlight');
  });

  // BDA/IDP Sync state
  const [syncingDirection, setSyncingDirection] = useState<string | null>(null); // Track which sync is running
  const [syncSuccess, setSyncSuccess] = useState(false);
  const [syncSuccessMessage, setSyncSuccessMessage] = useState('');
  const [syncError, setSyncError] = useState<string | null>(null);
  const [bdaProjectCreating, setBdaProjectCreating] = useState(false); // Track if BDA project is being created
  const [showSyncToBdaConfirmModal, setShowSyncToBdaConfirmModal] = useState(false);

  // BDA project selection modal state
  const [showSyncFromBdaModal, setShowSyncFromBdaModal] = useState(false);
  const [syncFromBdaArnInput, setSyncFromBdaArnInput] = useState('');
  const [syncFromBdaMode, setSyncFromBdaMode] = useState<string>('replace'); // 'replace' or 'merge'

  const editorRef = useRef<Parameters<OnMount>[0] | null>(null);
  // Track URL tab param to prevent mergedConfig useEffect from overriding it
  const urlTabParamRef = useRef<string | null>(null);

  // Compute whether there are unsaved changes by comparing formValues with mergedConfig
  const hasUnsavedChanges = useMemo(() => {
    if (!mergedConfig || !formValues || Object.keys(formValues).length === 0) {
      return false;
    }
    // Check if form values changed
    const formChanged = JSON.stringify(formValues) !== JSON.stringify(mergedConfig);
    // Check if version description changed
    const descriptionChanged = versionDescription !== (currentVersion?.description || '');

    return formChanged || descriptionChanged;
  }, [formValues, mergedConfig, versionDescription, currentVersion?.description]);

  // Ask before tab close, an in-app link, or browser Back or Forward would lose the
  // unsaved changes, on every attempt until they are saved or discarded. A
  // `hashchange` listener could not: it fires after the router has already rendered
  // the next page, so declining put the old URL back over a page that had gone.
  useUnsavedChangesGuard(hasUnsavedChanges, intl.formatMessage(messages.unsavedChanges));

  // Discard unsaved changes by re-loading the current config from server
  const handleDiscardChanges = useCallback(async () => {
    await fetchConfiguration(currentVersionName, false);
    setVersionDescription(currentVersion?.description || '');
  }, [currentVersionName, currentVersion?.description, fetchConfiguration]);

  // Blueprint sync actions are only relevant when this is a Blueprint-mode configuration.
  const isBdaConfigActive = usesAwsBlueprints(mergedConfig) || usesAwsBlueprints(formValues);
  // The service the saved profile selects: a sync runs on the saved configuration only.
  const selectedBlueprintService = blueprintService(mergedConfig);
  const selectedBlueprintServiceName = blueprintServiceName(selectedBlueprintService, intl);

  // What the server refused about the routing table on the last save, for the Routing tab.
  const routingServerError = routingRefusal(saveError);

  // Explains, on hover, why the primary Save changes button is disabled for
  // stack-managed / default versions (mirrors the button's disabled condition).
  const saveChangesDisabledReason =
    currentVersionName === 'default' || currentVersion?.managed === true ? STACK_MANAGED_DISABLED_REASON : undefined;

  // `default` and the stack-managed profiles cannot be saved here, so their settings are
  // shown read-only rather than as controls that respond and then cannot be kept; the
  // read-only alert above the form says why and offers Save as Profile.
  const canEditProfile = canWrite && !(currentVersionName === 'default' || currentVersion?.managed === true);

  // Initialize form values from merged config
  useEffect(() => {
    if (mergedConfig) {
      console.log('Setting form values from mergedConfig:', mergedConfig);

      // Make a deep copy to ensure we're not dealing with references
      // Clear schemas first to ensure clean state
      setExtractionSchema(null);
      setRuleSchema(null);

      // Switch to configuration tab when version changes — unless a URL tab param was specified
      // Check URL directly each time to handle async version loading (multiple mergedConfig updates)
      const currentHash = window.location.hash;
      const currentUrlParams = new URLSearchParams(currentHash.split('?')[1] || '');
      const currentTabParam = currentUrlParams.get('tab');
      if (currentTabParam) {
        openTabParam(currentTabParam);
      } else {
        setConfigBuilderActiveTab('configuration');
      }

      const formData = JSON.parse(JSON.stringify(mergedConfig));
      setFormValues(formData);

      // Initialize extraction schema from config (stored in classes field)
      if (mergedConfig.classes) {
        setExtractionSchema(mergedConfig.classes as unknown[]);
      }

      // Initialize rule schema from config (stored in policy_classes field)
      if (mergedConfig.policy_classes) {
        setRuleSchema(mergedConfig.policy_classes as unknown[]);
      }

      // Set both JSON and YAML content
      const jsonString = JSON.stringify(mergedConfig, null, 2);
      setJsonContent(jsonString);

      try {
        const yamlString = yaml.dump(mergedConfig);
        setYamlContent(yamlString);
      } catch (e) {
        console.error('Error converting to YAML:', e);
        setYamlContent('# Error converting to YAML');
      }
    }
  }, [mergedConfig]);

  // Process schema to convert custom types to standard JSON Schema format
  const processSchema = (inputSchema: Record<string, unknown>): Record<string, unknown> | null => {
    try {
      const processedSchema: { type: string; properties: Record<string, Record<string, unknown>>; required: unknown } = {
        type: 'object',
        properties: {},
        required: inputSchema.required || [],
      };

      // Process schema properties to handle custom types like 'list'
      if (inputSchema.properties) {
        Object.entries(inputSchema.properties as Record<string, Record<string, unknown>>).forEach(([key, prop]) => {
          // Convert 'list' type to proper JSON Schema array type (for backwards compatibility)
          if (prop.type === 'list' || prop.type === 'array') {
            processedSchema.properties[key] = {
              type: 'array',
              items: (prop.items as Record<string, unknown>) || {},
            };

            // Process nested items if they have custom types
            const items = prop.items as Record<string, unknown> | undefined;
            if (items && items.type === 'object' && items.properties) {
              const itemProps: Record<string, Record<string, unknown>> = {};
              Object.entries(items.properties as Record<string, Record<string, unknown>>).forEach(([itemKey, itemProp]) => {
                if (itemProp.type === 'list' || itemProp.type === 'array') {
                  itemProps[itemKey] = {
                    type: 'array',
                    items: (itemProp.items as Record<string, unknown>) || {},
                  };
                } else if (itemProp.type === 'number' || itemProp.type === 'integer') {
                  // For number types, we'll use a more flexible approach
                  // Instead of using oneOf, we'll just use type: ["number", "string"]
                  // This is more widely supported in JSON Schema implementations
                  itemProps[itemKey] = {
                    type: ['number', 'string'],
                  };

                  // Copy over any constraints
                  if (itemProp.minimum !== undefined) {
                    itemProps[itemKey].minimum = itemProp.minimum;
                  }
                  if (itemProp.maximum !== undefined) {
                    itemProps[itemKey].maximum = itemProp.maximum;
                  }
                } else {
                  itemProps[itemKey] = itemProp;
                }
              });
              (processedSchema.properties[key].items as Record<string, unknown>).properties = itemProps;
              (processedSchema.properties[key].items as Record<string, unknown>).required =
                (items as Record<string, unknown>).required || [];
            }
          } else if (prop.type === 'number' || prop.type === 'integer') {
            // For number types, we'll use a more flexible approach
            // Instead of using oneOf, we'll just use type: ["number", "string"]
            // This is more widely supported in JSON Schema implementations
            processedSchema.properties[key] = {
              type: ['number', 'string'],
            };

            // Copy over any constraints
            if (prop.minimum !== undefined) {
              processedSchema.properties[key].minimum = prop.minimum;
            }
            if (prop.maximum !== undefined) {
              processedSchema.properties[key].maximum = prop.maximum;
            }
          } else {
            // For non-list types, keep the original schema
            processedSchema.properties[key] = prop;
          }
        });
      }

      return processedSchema;
    } catch (e) {
      console.error('Error processing schema:', e);
      return null;
    }
  };

  // Validate YAML content against the schema
  const validateYamlContent = (yamlString: string): { message: string }[] => {
    if (!schema) return [];

    try {
      // Convert YAML to JSON object
      const parsedYaml = yaml.load(yamlString);
      if (!parsedYaml) return [{ message: 'Empty or invalid YAML content' }];

      // Perform schema validation manually
      const errors: { message: string }[] = [];

      // Check required fields
      if (schema.required) {
        (schema.required as string[]).forEach((field) => {
          if ((parsedYaml as Record<string, unknown>)[field] === undefined) {
            errors.push({ message: `Required field '${field}' is missing` });
          }
        });
      }

      // Validate property types and constraints
      if (schema.properties && parsedYaml) {
        Object.entries(schema.properties as Record<string, Record<string, unknown>>).forEach(([key, prop]) => {
          const value = (parsedYaml as Record<string, unknown>)[key];

          // Skip validation if value is undefined (already handled by required check)
          if (value === undefined) return;

          // Skip deep validation for classes and policy_classes fields - they have their own complex JSON Schema structure
          // Just check they're arrays if present
          if (key === 'classes' || key === 'policy_classes') {
            if (!Array.isArray(value)) {
              errors.push({ message: `Field '${key}' must be an array` });
            }
            return;
          }

          // Type validation
          if (prop.type === 'number' || prop.type === 'integer') {
            // For YAML validation, we'll be more permissive
            // We'll accept any string or number, but we'll still validate constraints
            // if the value can be converted to a number
            if (typeof value !== 'number' && typeof value !== 'string') {
              errors.push({ message: `Field '${key}' must be a number or a string` });
            } else {
              // Try to convert to number for constraint validation
              let numValue: number | undefined;
              let isValidNumber = false;

              if (typeof value === 'number') {
                numValue = value;
                isValidNumber = true;
              } else if (typeof value === 'string') {
                // Try to parse the string as a number
                numValue = parseFloat(value);
                isValidNumber = !Number.isNaN(numValue) && /^-?\d*\.?\d*$/.test(value);
              }

              // Only check constraints if it's a valid number
              if (isValidNumber && numValue !== undefined) {
                if (prop.minimum !== undefined && numValue < Number(prop.minimum)) {
                  errors.push({ message: `Field '${key}' must be at least ${prop.minimum}` });
                }
                if (prop.maximum !== undefined && numValue > Number(prop.maximum)) {
                  errors.push({ message: `Field '${key}' must be at most ${prop.maximum}` });
                }
              }
            }
          } else if (prop.type === 'string') {
            if (typeof value !== 'string') {
              errors.push({ message: `Field '${key}' must be a string` });
            } else {
              // Check string constraints
              if (prop.minLength !== undefined && value.length < Number(prop.minLength)) {
                errors.push({ message: `Field '${key}' must be at least ${prop.minLength} characters` });
              }
              if (prop.maxLength !== undefined && value.length > Number(prop.maxLength)) {
                errors.push({ message: `Field '${key}' must be at most ${prop.maxLength} characters` });
              }
              if (prop.pattern && !new RegExp(String(prop.pattern)).test(value)) {
                errors.push({ message: `Field '${key}' does not match required pattern` });
              }
            }
          } else if (prop.type === 'boolean') {
            if (typeof value !== 'boolean') {
              errors.push({ message: `Field '${key}' must be a boolean` });
            }
          } else if (prop.type === 'array' || prop.type === 'list') {
            if (!Array.isArray(value)) {
              errors.push({ message: `Field '${key}' must be an array` });
            } else {
              // Check array constraints
              if (prop.minItems !== undefined && value.length < Number(prop.minItems)) {
                errors.push({ message: `Field '${key}' must have at least ${prop.minItems} items` });
              }
              if (prop.maxItems !== undefined && value.length > Number(prop.maxItems)) {
                errors.push({ message: `Field '${key}' must have at most ${prop.maxItems} items` });
              }

              // Validate array items if schema is provided
              const propItems = prop.items as Record<string, unknown> | undefined;
              if (propItems && propItems.type && value.length > 0) {
                value.forEach((item, index) => {
                  if (propItems.type === 'object' && propItems.properties) {
                    // Validate object properties in array items
                    Object.entries(propItems.properties as Record<string, Record<string, unknown>>).forEach(([itemKey, itemProp]) => {
                      const itemValue = (item as Record<string, unknown>)[itemKey];

                      // Check if required
                      if (propItems.required && (propItems.required as string[]).includes(itemKey) && itemValue === undefined) {
                        errors.push({ message: `Item ${index} in '${key}' is missing required field '${itemKey}'` });
                      }

                      // Type validation for item properties
                      if (itemValue !== undefined) {
                        if (itemProp.type === 'string' && typeof itemValue !== 'string') {
                          errors.push({ message: `Field '${itemKey}' in item ${index} of '${key}' must be a string` });
                        } else if (itemProp.type === 'number' || itemProp.type === 'integer') {
                          // For YAML validation, we'll be more permissive
                          if (typeof itemValue !== 'number' && typeof itemValue !== 'string') {
                            errors.push({
                              message: `Field '${itemKey}' in item ${index} of '${key}' must be a number or a string`,
                            });
                          } else {
                            // Try to convert to number for constraint validation
                            let numValue: number | undefined;
                            let isValidNumber = false;

                            if (typeof itemValue === 'number') {
                              numValue = itemValue;
                              isValidNumber = true;
                            } else if (typeof itemValue === 'string') {
                              // Try to parse the string as a number
                              numValue = parseFloat(itemValue);
                              isValidNumber = !Number.isNaN(numValue) && /^-?\d*\.?\d*$/.test(itemValue);
                            }

                            // Only check constraints if it's a valid number
                            if (
                              isValidNumber &&
                              numValue !== undefined &&
                              itemProp.minimum !== undefined &&
                              numValue < Number(itemProp.minimum)
                            ) {
                              errors.push({
                                message: `Field '${itemKey}' in item ${index} of '${key}' must be ` + `at least ${itemProp.minimum}`,
                              });
                            }
                            if (
                              isValidNumber &&
                              numValue !== undefined &&
                              itemProp.maximum !== undefined &&
                              numValue > Number(itemProp.maximum)
                            ) {
                              errors.push({
                                message: `Field '${itemKey}' in item ${index} of '${key}' must be ` + `at most ${itemProp.maximum}`,
                              });
                            }
                          }
                        } else if (itemProp.type === 'boolean' && typeof itemValue !== 'boolean') {
                          errors.push({ message: `Field '${itemKey}' in item ${index} of '${key}' must be a boolean` });
                        }
                      }
                    });
                  } else if (propItems.type === 'string' && typeof item !== 'string') {
                    errors.push({ message: `Item ${index} in '${key}' must be a string` });
                  } else if (propItems.type === 'number' || propItems.type === 'integer') {
                    // For YAML validation, we'll be more permissive
                    if (typeof item !== 'number' && typeof item !== 'string') {
                      errors.push({
                        message: `Item ${index} in '${key}' must be a number or a string`,
                      });
                    } else {
                      // Try to convert to number for constraint validation
                      let numValue: number | undefined;
                      let isValidNumber = false;

                      if (typeof item === 'number') {
                        numValue = item;
                        isValidNumber = true;
                      } else if (typeof item === 'string') {
                        // Try to parse the string as a number
                        numValue = parseFloat(item);
                        isValidNumber = !Number.isNaN(numValue) && /^-?\d*\.?\d*$/.test(item);
                      }

                      // Only check constraints if it's a valid number
                      if (
                        isValidNumber &&
                        numValue !== undefined &&
                        (propItems as Record<string, unknown>).minimum !== undefined &&
                        numValue < Number((propItems as Record<string, unknown>).minimum)
                      ) {
                        errors.push({
                          message: `Item ${index} in '${key}' must be at least ${(propItems as Record<string, unknown>).minimum}`,
                        });
                      }
                      if (
                        isValidNumber &&
                        numValue !== undefined &&
                        (propItems as Record<string, unknown>).maximum !== undefined &&
                        numValue > Number((propItems as Record<string, unknown>).maximum)
                      ) {
                        errors.push({
                          message: `Item ${index} in '${key}' must be at most ${(propItems as Record<string, unknown>).maximum}`,
                        });
                      }
                    }
                  } else if (propItems?.type === 'boolean' && typeof item !== 'boolean') {
                    errors.push({ message: `Item ${index} in '${key}' must be a boolean` });
                  }
                });
              }
            }
          } else if (prop.type === 'object') {
            if (typeof value !== 'object' || value === null || Array.isArray(value)) {
              errors.push({ message: `Field '${key}' must be an object` });
            } else if (prop.properties) {
              // Validate nested object properties
              Object.entries(prop.properties).forEach(([nestedKey]) => {
                const nestedValue = (value as Record<string, unknown>)[nestedKey];

                // Check if required
                if (prop.required && (prop.required as string[]).includes(nestedKey) && nestedValue === undefined) {
                  errors.push({ message: `Object '${key}' is missing required field '${nestedKey}'` });
                }
              });
            }
          }

          // Check enum values
          if (prop.enum && !(prop.enum as unknown[]).includes(value)) {
            errors.push({ message: `Field '${key}' must be one of: ${(prop.enum as string[]).join(', ')}` });
          }
        });
      }

      return errors;
    } catch (e) {
      return [{ message: `Invalid YAML: ${(e as Error).message}` }];
    }
  };

  const handleEditorDidMount: OnMount = (editor, monaco): void => {
    editorRef.current = editor;

    // Set up JSON schema validation if schema is available
    if (schema) {
      try {
        // Process the schema once
        const processedSchema = processSchema(schema);

        if (processedSchema) {
          // Create the JSON Schema configuration
          const jsonSchema = {
            uri: 'http://myserver/schema.json',
            fileMatch: ['*'],
            schema: processedSchema,
          };

          // Set the diagnostics options with the processed schema for JSON
          monaco.languages.json.jsonDefaults.setDiagnosticsOptions({
            validate: true,
            schemas: [jsonSchema],
            allowComments: false,
            trailingCommas: 'error',
          });

          console.log('Processed JSON Schema:', processedSchema);

          // For YAML, we'll use manual validation in the onChange handler
          // since Monaco doesn't have built-in YAML schema validation
          if (viewMode === 'yaml') {
            // Initial validation of YAML content
            const yamlErrors = validateYamlContent(yamlContent);
            if (yamlErrors.length > 0) {
              setValidationErrors(yamlErrors);
            }
          }
        }
      } catch (e) {
        console.error('Error setting up schema validation:', e);
      }
    }
  };

  // Handle changes in the JSON editor
  const handleJsonEditorChange = (value: string | undefined): void => {
    setJsonContent(value ?? '');
    try {
      const parsedValue = JSON.parse(value ?? '');
      setFormValues(parsedValue);

      // Update YAML when JSON changes
      try {
        const yamlString = yaml.dump(parsedValue);
        setYamlContent(yamlString);
      } catch (yamlErr) {
        console.error('Error converting to YAML:', yamlErr);
      }

      setValidationErrors([]);
    } catch (e) {
      setValidationErrors([{ message: `Invalid JSON: ${(e as Error).message}` }]);
    }
  };

  // Handle changes in the YAML editor
  const handleYamlEditorChange = (value: string | undefined): void => {
    setYamlContent(value ?? '');
    try {
      const parsedValue = yaml.load(value ?? '') as Record<string, unknown>;
      setFormValues(parsedValue);

      // Update JSON when YAML changes
      try {
        const jsonString = JSON.stringify(parsedValue, null, 2);
        setJsonContent(jsonString);
      } catch (jsonErr) {
        console.error('Error converting to JSON:', jsonErr);
      }

      // Validate YAML against schema
      if (schema) {
        const schemaErrors = validateYamlContent(value ?? '');
        setValidationErrors(schemaErrors);
      } else {
        setValidationErrors([]);
      }
    } catch (e) {
      setValidationErrors([{ message: `Invalid YAML: ${(e as Error).message}` }]);
    }
  };

  // Validate the current content based on view mode
  const validateCurrentContent = () => {
    if (!schema) return [];

    try {
      if (viewMode === 'json') {
        // For JSON, we rely on Monaco's built-in validation
        // But we can do a basic parse check here
        JSON.parse(jsonContent);
        return [];
      }
      if (viewMode === 'yaml') {
        // For YAML, use our custom validation
        return validateYamlContent(yamlContent);
      }
      return [];
    } catch (e) {
      return [{ message: `Invalid ${viewMode.toUpperCase()}: ${(e as Error).message}` }];
    }
  };

  const handleSave = async (saveAsDefault = false): Promise<void> => {
    // Validate content before saving
    const currentErrors = validateCurrentContent();

    if (currentErrors.length > 0) {
      setValidationErrors(currentErrors);
      setSaveError('Cannot save: Configuration contains validation errors');
      return;
    }

    setIsSaving(true);
    setSaveError(null);

    try {
      // Simpler approach: Just compare the current form values with default values
      // and only include differences in our version config
      const customConfigToSave: Record<string, unknown> = {};

      // Helper function to compare values - returns a new object
      const compareWithDefault = (
        current: Record<string, unknown>,
        defaultObj: Record<string, unknown>,
        path = '',
      ): Record<string, unknown> => {
        // Add debugging for granular assessment
        if (path.includes('granular')) {
          console.log(`DEBUG: compareWithDefault called with path '${path}':`, {
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring - Debug logging with controlled internal data
            current,
            currentType: typeof current,
            defaultObj,
            defaultType: typeof defaultObj,
            currentIsNull: current === null,
            currentIsUndefined: current === undefined,
            defaultIsNull: defaultObj === null,
            defaultIsUndefined: defaultObj === undefined,
          });
        }

        // Make a new result object each time to avoid mutation
        const newResult = {};

        // Skip comparison for null/undefined objects (but not false values!)
        if (current === null || current === undefined || defaultObj === null || defaultObj === undefined) {
          // If current exists but default doesn't, this is a customization
          if (current !== null && current !== undefined && (defaultObj === null || defaultObj === undefined)) {
            return { [path]: current };
          }
          return {};
        }

        // Handle different types
        if (typeof current !== typeof defaultObj) {
          return { [path]: current };
        }

        // Handle arrays
        if (Array.isArray(current)) {
          if (!Array.isArray(defaultObj)) {
            return { [path]: current };
          }

          // Special case: if current array is empty but default is not empty,
          // we need to explicitly save the empty array to override the default
          if (current.length === 0 && defaultObj.length > 0) {
            return { [path]: current };
          }

          // If lengths are different, arrays are different
          if (current.length !== defaultObj.length) {
            return { [path]: current };
          }

          // Check each array element
          let isDifferent = false;
          for (let i = 0; i < current.length; i += 1) {
            // Use += 1 instead of ++
            // For objects in arrays, recursively compare
            if (typeof current[i] === 'object' && current[i] !== null && typeof defaultObj[i] === 'object' && defaultObj[i] !== null) {
              const nestedPath = path ? `${path}[${i}]` : `[${i}]`;
              const nestedDiff = compareWithDefault(current[i], defaultObj[i], nestedPath);

              if (Object.keys(nestedDiff).length > 0) {
                isDifferent = true;
                // No need to continue, we know the array is different
                break;
              }
            }
            // For primitive values, direct compare
            else if (JSON.stringify(current[i]) !== JSON.stringify(defaultObj[i])) {
              isDifferent = true;
              break;
            }
          }

          if (isDifferent) {
            return { [path]: current };
          }
          return {};
        }

        // Handle objects (non-arrays)
        if (typeof current === 'object') {
          const keys = new Set([...Object.keys(current), ...Object.keys(defaultObj)]);
          let allResults = {};

          keys.forEach((key) => {
            const newPath = path ? `${path}.${key}` : key;

            // Add debugging for granular assessment
            if (newPath.includes('granular')) {
              console.log(`DEBUG: Comparing object key '${key}' at path '${newPath}':`, {
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring - Debug logging with controlled internal data
                currentValue: current[key],
                defaultValue: defaultObj[key],
                keyInCurrent: key in current,
                keyInDefault: key in defaultObj,
              });
            }

            // If key exists in current but not in default
            if (!(key in defaultObj) && key in current) {
              allResults = { ...allResults, [newPath]: current[key] };
            }
            // If key exists in both, compare recursively
            else if (key in defaultObj && key in current) {
              const nestedResults = compareWithDefault(
                current[key] as Record<string, unknown>,
                defaultObj[key] as Record<string, unknown>,
                newPath,
              );

              // Add debugging for granular assessment
              if (newPath.includes('granular')) {
                console.log(`DEBUG: Recursive call result for '${newPath}':`, {
                  // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring - Debug logging with controlled internal data
                  nestedResults,
                  nestedResultsKeys: Object.keys(nestedResults),
                  nestedResultsLength: Object.keys(nestedResults).length,
                });
              }

              allResults = { ...allResults, ...nestedResults };
            }
          });

          return allResults;
        }

        // Handle primitive values - use numeric equivalence for numbers
        // This prevents false positives when Pydantic converts int to float (5 vs 5.0)
        if (isNumericValue(current) && isNumericValue(defaultObj)) {
          // Use numeric comparison for values that can be interpreted as numbers
          if (!areNumericValuesEqual(current, defaultObj)) {
            console.log(`DEBUG: Numeric difference detected at path '${path}':`, {
              // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring - Debug logging with controlled internal data
              current,
              currentType: typeof current,
              defaultObj,
              defaultType: typeof defaultObj,
            });
            const result = { [path]: current };
            return result;
          }
          // Numerically equal, no difference
          return newResult;
        }

        // Non-numeric primitive comparison
        if (current !== defaultObj) {
          console.log(`DEBUG: Primitive difference detected at path '${path}':`, {
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring - Debug logging with controlled internal data
            current,
            currentType: typeof current,
            defaultObj,
            defaultType: typeof defaultObj,
            areEqual: current === defaultObj,
            areStrictEqual: current !== defaultObj,
          });
          const result = { [path]: current };
          console.log(`DEBUG: Returning primitive difference result:`, result);
          return result;
        }

        return newResult;
      };

      let configToSave;

      if (saveAsDefault) {
        // When saving as default, merge form changes with complete Custom config
        // This ensures we capture both:
        // 1. User's form edits (formValues)
        // 2. Fields not in form like notes, system_prompt, task_prompt (from customConfig)
        const mergedConfigToSave = deepMerge(customConfig || {}, formValues);
        configToSave = { ...mergedConfigToSave, saveAsDefault: true };
        console.log('Saving merged config as new Default:', configToSave);
      } else {
        // CRITICAL: Compare formValues against mergedConfig (what user SEES and EDITS from)
        // mergedConfig = Default + Custom (the complete config displayed to user)
        // This ensures we only send actual user changes as the diff
        // Backend will merge this diff into existing Custom, preserving all other fields
        console.log('DEBUG: About to compare formValues with mergedConfig:', {
          formValues,
          mergedConfig,
          granularInFormValues: (
            (formValues?.extraction as Record<string, unknown> | undefined)?.confidence as Record<string, unknown> | undefined
          )?.granular,
          granularInMergedConfig: (
            (mergedConfig?.extraction as Record<string, unknown> | undefined)?.confidence as Record<string, unknown> | undefined
          )?.granular,
        });
        const differences = compareWithDefault(formValues, mergedConfig ?? {});
        console.log('DEBUG: Differences found by compareWithDefault:', differences);

        // Flatten path results into a proper object structure - revised to avoid ESLint errors
        const buildObjectFromPaths = (paths: Record<string, unknown>): Record<string, unknown> => {
          // Create a fresh result object
          const newResult: Record<string, unknown> = {};

          Object.entries(paths).forEach(([path, value]) => {
            if (!path) return; // Skip empty paths

            // For paths with dots, build nested structure
            if (path.includes('.') || path.includes('[')) {
              // Handle array notation
              if (path.includes('[')) {
                // Arrays need special handling
                // This is simplified - we'll include the whole array when it's customized
                const arrayPath = path.split('[')[0];
                if (!Object.prototype.hasOwnProperty.call(newResult, arrayPath)) {
                  // Find the array in formValues
                  const arrayValue = path.split('.').reduce<Record<string, unknown> | undefined>((acc, part) => {
                    if (!acc) return undefined;
                    return acc[part.replace(/\[\d+\]$/, '')] as Record<string, unknown> | undefined;
                  }, formValues);

                  if (arrayValue) {
                    // Create a new object with this property
                    Object.assign(newResult, { [arrayPath]: arrayValue });
                  }
                }
              } else {
                // Regular object paths
                const parts = path.split('.');

                // Build an object to merge
                const objectToMerge: Record<string, unknown> = {};
                let current: Record<string, unknown> = objectToMerge;

                // Build nested structure without modifying existing objects
                for (let i = 0; i < parts.length - 1; i += 1) {
                  // Use += 1 instead of ++
                  current[parts[i]] = {};
                  current = current[parts[i]] as Record<string, unknown>; // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop.prototype-pollution-loop - Index from controlled array iteration
                }

                // Set the value at the final path - IMPORTANT: preserve boolean false values!
                current[parts[parts.length - 1]] = value;

                // Deep merge this into result
                const deepMergeNested = (target: Record<string, unknown>, source: Record<string, unknown>): Record<string, unknown> => {
                  const output = { ...target };

                  Object.keys(source).forEach((key) => {
                    if (source[key] && typeof source[key] === 'object' && !Array.isArray(source[key])) {
                      if (target[key] && typeof target[key] === 'object') {
                        output[key] = deepMergeNested(target[key] as Record<string, unknown>, source[key] as Record<string, unknown>);
                      } else {
                        output[key] = { ...(source[key] as Record<string, unknown>) };
                      }
                    } else {
                      // CRITICAL FIX: Always set the value, including boolean false
                      output[key] = source[key];
                    }
                  });

                  return output;
                };

                // Merge into result without modifying original objects
                Object.assign(newResult, deepMergeNested(newResult, objectToMerge));
              }
            } else {
              // For top-level values, create a new object with the property
              Object.assign(newResult, { [path]: value });
            }
          });

          return newResult;
        };

        // Convert the difference paths to a proper nested structure
        const builtObject = buildObjectFromPaths(differences);
        console.log('DEBUG: Built object from paths:', builtObject);

        // Include classes ONLY if they changed from mergedConfig (what user sees)
        // This prevents unnecessarily sending the entire classes array on every save
        if (formValues.classes && Array.isArray(formValues.classes)) {
          const classesChanged = JSON.stringify(formValues.classes) !== JSON.stringify(mergedConfig?.classes);
          if (classesChanged) {
            builtObject.classes = formValues.classes;
            console.log('DEBUG: Including modified document schema (classes) in save:', formValues.classes);
          } else {
            console.log('DEBUG: Classes unchanged, not including in save');
          }
        }

        // CRITICAL: Always include the current rule schema (policy_classes) if it exists OR is explicitly empty
        // This ensures empty arrays are saved (to wipe all rule classes) and prevents schema loss
        if (formValues.policy_classes && Array.isArray(formValues.policy_classes)) {
          builtObject.policy_classes = formValues.policy_classes;
          console.log('DEBUG: Including rule schema (policy_classes) in save:', formValues.policy_classes);
        }

        // CRITICAL: Always include the current rule schema (policy_classes) if it exists OR is explicitly empty
        // This ensures empty arrays are saved (to wipe all rule classes) and prevents schema loss
        if (formValues.policy_classes && Array.isArray(formValues.policy_classes)) {
          builtObject.policy_classes = formValues.policy_classes;
          console.log('DEBUG: Including rule schema (policy_classes) in save:', formValues.policy_classes);
        }

        // CRITICAL: If there are no differences AND no schema changes AND no description changes, don't send update to backend
        // This prevents unnecessary API calls and potential data issues
        const descriptionChanged = versionDescription !== (currentVersion?.description || '');
        if (Object.keys(builtObject).length === 0 && !descriptionChanged) {
          console.log('No changes detected, skipping save');
          setSuccessMessage('No changes to save.');
          return;
        }

        // If only description changed, ensure we still send an update
        if (Object.keys(builtObject).length === 0 && descriptionChanged) {
          console.log('Only description changed, proceeding with save');
        }

        Object.assign(customConfigToSave, builtObject);
        configToSave = customConfigToSave;
        console.log('Saving customized config:', configToSave);
      }

      console.log('Save parameters:', { currentVersionName, configToSave, versionDescription });
      // The server's reason for refusing the save (a hook-only profile that names a
      // Bedrock model, a routing rule) is shown in the save's alert, above the editor,
      // which stays as it is so the user can correct what it names.
      let refusal: string | null = null;
      const success = await updateConfiguration(currentVersionName, configToSave, versionDescription, {
        onError: (message) => {
          refusal = message;
        },
      });

      if (success) {
        setSuccessMessage(saveAsDefault ? 'Configuration saved as new default.' : 'Configuration saved successfully.');
        if (saveAsDefault) {
          setShowSaveAsDefaultModal(false);
        }
        // Refresh versions list after successful save
        await fetchVersions();
      } else {
        setSaveError(refusal || 'Failed to save configuration. Please try again.');
      }
    } catch (err) {
      console.error('Save error:', err);
      setSaveError(`Error: ${(err as Error).message}`);
    } finally {
      setIsSaving(false);
    }
  };

  // Inline validation for the "save current edits as a new profile" name. The
  // name is prefilled with `<profile>-copy`, which may already exist after the
  // first copy — and saving onto an existing profile overwrites it, so the
  // collision has to be caught before the user clicks Save, not after.
  const saveAsVersionNameError = useMemo(() => {
    const name = saveAsVersionName.trim();
    if (!name) return '';
    if (!/^[a-zA-Z0-9._-]+$/.test(name)) {
      return 'Profile name can only contain letters, numbers, periods, hyphens, and underscores';
    }
    if (name.length > 50) return 'Profile name cannot exceed 50 characters';
    if (name === 'default') return 'Cannot use "default" as a profile name — it is reserved';
    if (versions.some((v) => v.versionName === name)) {
      return `A configuration profile named "${name}" already exists — choose a different name`;
    }
    return createAbility.nameError(name);
  }, [saveAsVersionName, versions, createAbility]);

  const handleSaveAsVersion = async () => {
    // Validate content before saving
    const currentErrors = validateCurrentContent();

    if (currentErrors.length > 0) {
      setValidationErrors(currentErrors);
      setSaveError('Cannot save: Configuration contains validation errors');
      return;
    }

    setIsSaving(true);
    setSaveError(null);

    try {
      // Send merged config like "Save as default" - ensures all fields are captured
      const builtObject = deepMerge(customConfig || {}, formValues);

      // `copyOf` names the open profile. The server checks it is within the caller's
      // scope, judges the copy's routing rules against that profile's (an Author may
      // not change them, and would otherwise be refused for differing from
      // `default`'s), and relaxes the save checks only when the routing section is
      // that profile's unchanged (#2365, #2366).
      const result = await saveAsNewVersion({ ...builtObject, copyOf: currentVersionName }, saveAsVersionName, saveAsVersionDescription);

      if (result.success) {
        // Replaces the save's own message, so its warnings are repeated here.
        setSuccessMessage([`Saved as new profile "${saveAsVersionName}".`, ...(result.warnings ?? [])].join(' '));
        setShowSaveAsVersionModal(false);
        setSaveAsVersionName('');
        setSaveAsVersionDescription('');

        // Select the new version and refresh
        // Open the new profile, which holds these edits now, so there is nothing to confirm leaving.
        navigate(configurationProfilePath(saveAsVersionName));
        await fetchVersions();
        await fetchConfiguration(saveAsVersionName);
      } else {
        setSaveAsVersionError(result.error || 'Failed to save as version. Please try again.');
      }
    } catch (err) {
      console.error('Save as version error:', err);
      setSaveError(`Error: ${(err as Error).message}`);
    } finally {
      setIsSaving(false);
    }
  };

  const handleFormChange = (newValues: Record<string, unknown>): void => {
    setFormValues(newValues);
    try {
      // Update both JSON and YAML content
      const jsonString = JSON.stringify(newValues, null, 2);
      setJsonContent(jsonString);

      try {
        const yamlString = yaml.dump(newValues);
        setYamlContent(yamlString);
      } catch (yamlErr) {
        console.error('Error converting to YAML:', yamlErr);
      }

      setValidationErrors([]);
    } catch (e) {
      setValidationErrors([{ message: `Error converting form values to JSON: ${(e as Error).message}` }]);
    }
  };

  const formatJson = () => {
    if (editorRef.current && viewMode === 'json') {
      editorRef.current.getAction('editor.action.formatDocument')?.run();
    }
  };

  const formatYaml = () => {
    if (editorRef.current && viewMode === 'yaml') {
      editorRef.current.getAction('editor.action.formatDocument')?.run();

      // Re-validate after formatting
      setTimeout(() => {
        const errors = validateYamlContent(yamlContent);
        setValidationErrors(errors);
      }, 100);
    }
  };

  const handleResetAllToDefault = async () => {
    setIsSaving(true);
    setSaveError(null);

    try {
      // Reset custom configuration by sending a special reset flag
      // Backend will clear Custom, and on next read it will copy Default -> Custom
      const success = await updateConfiguration(currentVersionName, { resetToDefault: true });

      if (success) {
        setSuccessMessage('Configuration reset to default.');
        setShowResetModal(false);
        // Refresh to show the restored default configuration
        await fetchConfiguration(currentVersionName);
        // Reset description to current version's description
        setVersionDescription(currentVersion?.description || '');
        // A reset can turn the profile's hook-only setting off, which the app reads from the list.
        await fetchVersions();
      } else {
        setSaveError('Failed to reset configuration. Please try again.');
      }
    } catch (err) {
      console.error('Reset error:', err);
      setSaveError(`Error: ${(err as Error).message}`);
    } finally {
      setIsSaving(false);
    }
  };

  // Handler for BDA/IDP sync with direction support and optional BDA project ARN
  // Handler for BDA/IDP sync with direction support and optional BDA project ARN
  const handleSyncBdaIdp = async (
    direction: BdaSyncDirection = 'bidirectional',
    bdaProjectArn?: string,
    syncMode = 'replace',
  ): Promise<void> => {
    setSyncingDirection(direction);
    setSyncSuccess(false);
    setSyncSuccessMessage('');
    setSyncError(null);

    try {
      logger.debug(`Starting BDA/IDP sync with direction: ${direction}, mode: ${syncMode}, bdaProjectArn: ${bdaProjectArn || 'auto'}...`);

      // Check if BDA project ARN exists before syncing (for new projects)
      const hadBdaProject = currentVersion?.bdaProjectArn;

      // If syncing to BDA and no project existed, show creating status BEFORE the sync call
      // This provides user feedback while waiting for backend to create and save ARN
      if (direction === 'idp_to_bda' && !hadBdaProject) {
        setBdaProjectCreating(true);
      }

      const response = await requestBdaSync({ versionName: currentVersionName, direction, syncMode, bdaProjectArn });

      logger.debug('Sync API response:', response);

      if (response?.success) {
        setSyncSuccess(true);
        const syncedMessage = {
          bda_to_idp: blueprintMessages.syncedFrom,
          idp_to_bda: blueprintMessages.syncedTo,
          bidirectional: blueprintMessages.syncedBoth,
        }[direction];
        setSyncSuccessMessage(String(response.message || intl.formatMessage(syncedMessage)));

        // If there are partial failures, also show the error details
        const syncErr = response.error;
        if (syncErr && syncErr.type === 'PARTIAL_SYNC_ERROR') {
          // Show both success and error for partial failures
          setTimeout(() => {
            setSyncError(syncErr.message ?? null);
          }, 100); // Small delay to show success first
        }

        // Refresh configuration to show any new classes
        await fetchConfiguration(currentVersionName);

        // Refresh versions list to update BDA project ARN metadata
        await fetchVersions();

        // If we showed creating status, keep it visible for a moment then clear
        if (direction === 'idp_to_bda' && !hadBdaProject) {
          // Small delay to ensure state updates complete and user sees the status
          await new Promise((resolve) => setTimeout(resolve, 1000));
          setBdaProjectCreating(false);
        }

        // Only auto-dismiss if there are no warnings in the message
        // Warnings indicate BDA limitations that users should read
        const hasWarnings = response.message?.includes('WARNING');
        if (!hasWarnings) {
          setTimeout(() => {
            setSyncSuccess(false);
            setSyncSuccessMessage('');
          }, 5000);
        }
        logger.debug('BDA/IDP sync completed successfully');
      } else {
        const errorMsg = String(response?.error?.message || response?.message || 'Sync operation failed');
        setSyncError(errorMsg);
        setBdaProjectCreating(false); // Clear creating status on error
        logger.error('Sync failed:', errorMsg);
      }
    } catch (err) {
      logger.error('Sync error:', err);
      setSyncError(describeApiError(err, messages.syncAction, intl));
      setBdaProjectCreating(false); // Clear creating status on error
    } finally {
      setSyncingDirection(null);
    }
  };

  const handleExport = () => {
    try {
      let content;
      let mimeType;
      let fileExtension;

      if (exportFormat === 'yaml') {
        content = yaml.dump(mergedConfig);
        mimeType = 'text/yaml';
        fileExtension = 'yaml';
      } else {
        content = JSON.stringify(mergedConfig, null, 2);
        mimeType = 'application/json';
        fileExtension = 'json';
      }

      const blob = new Blob([content], { type: mimeType });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${exportFileName}.${fileExtension}`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      setShowExportModal(false);
    } catch (err) {
      setSaveError(`Export failed: ${(err as Error).message}`);
    }
  };

  // A link to a profile that does not exist, or that this user's scope does not include
  // (the list holds only the profiles in scope). The stack-managed default always exists.
  const profileMissing =
    versionsLoaded && !versionsError && currentVersionName !== 'default' && !versions.some((v) => v.versionName === currentVersionName);
  if (profileMissing) {
    return (
      <Container header={<Header variant="h1">{intl.formatMessage(messages.profileHeader, { profile: currentVersionName })}</Header>}>
        <Alert
          type="error"
          header={intl.formatMessage(messages.notFoundHeader)}
          action={<Button href={`#${CONFIGURATION_PATH}`}>{intl.formatMessage(messages.backToProfiles)}</Button>}
        >
          {intl.formatMessage(messages.notFoundBody, { profile: currentVersionName })}
        </Alert>
      </Container>
    );
  }

  if (loading) {
    return (
      <Container header={<Header variant="h2">Configuration</Header>}>
        <Box textAlign="center" padding="l">
          <Spinner size="large" />
          <Box padding="s">Loading configuration...</Box>
        </Box>
      </Container>
    );
  }

  if (error) {
    return (
      <Container header={<Header variant="h2">Configuration</Header>}>
        <Alert type="error" header="Error loading configuration">
          <SpaceBetween size="s">
            <div>{error}</div>
            <Box>
              <Button {...({ onClick: fetchConfiguration } as Record<string, unknown>)} variant="primary">
                Retry
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  if (!schema || !mergedConfig) {
    return (
      <Container header={<Header variant="h2">Configuration</Header>}>
        <Alert type="error" header="Configuration not available">
          <SpaceBetween size="s">
            <div>Unable to load configuration schema or values.</div>
            <Box>
              <Button {...({ onClick: fetchConfiguration } as Record<string, unknown>)} variant="primary">
                Retry
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  return (
    <SpaceBetween size="s">
      {historyProfile && (
        <ConfigRevisionHistoryPanel
          profileName={historyProfile}
          adminOnly={historyProfile === 'default' || currentVersion?.managed === true}
          visible={historyProfile !== null}
          onDismiss={() => setHistoryProfile(null)}
          onRestored={() => {
            // The restored configuration is now the profile's current one, so reload the
            // editor and the profile list (revision counters moved).
            fetchVersions();
            fetchConfiguration(currentVersionName);
          }}
        />
      )}

      <Modal
        visible={showResetModal}
        onDismiss={() => setShowResetModal(false)}
        header="Reset All to Default"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowResetModal(false)}>
                Cancel
              </Button>
              <Button variant="primary" onClick={handleResetAllToDefault} loading={isSaving}>
                Reset
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Box variant="span">Are you sure you want to reset all configuration settings to default values? This action cannot be undone.</Box>
      </Modal>

      <Modal
        visible={showSaveAsDefaultModal}
        onDismiss={() => setShowSaveAsDefaultModal(false)}
        header="Save as New Default"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowSaveAsDefaultModal(false)}>
                Cancel
              </Button>
              <Button variant="primary" onClick={() => handleSave(true)} loading={isSaving}>
                Save as Default
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="m">
          <Box variant="span">
            Are you sure you want to save the current configuration as the new default? This will replace the existing default configuration
            and cannot be undone.
          </Box>
          <Alert type="warning" header="Important: Version upgrade considerations">
            The default configuration may be overwritten when you update the solution to a new version. We recommend using the Export button
            to download and save your configuration so you can easily restore it after an upgrade if needed.
          </Alert>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showSaveAsVersionModal}
        onDismiss={() => setShowSaveAsVersionModal(false)}
        header="Save current edits as a new profile"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowSaveAsVersionModal(false)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                onClick={handleSaveAsVersion}
                loading={isSaving}
                disabled={!saveAsVersionName.trim() || !!saveAsVersionNameError}
              >
                Save as Profile
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {saveAsVersionError && (
            <Alert type="error" dismissible onDismiss={() => setSaveAsVersionError(null)} header="Error">
              {saveAsVersionError}
            </Alert>
          )}
          <Alert type="info">
            Saves the configuration <strong>as it currently stands in the editor</strong>, including unsaved edits, to a new profile.{' '}
            <strong>{currentVersionName}</strong> itself is left unchanged. To copy a profile&apos;s last saved state instead, use{' '}
            <strong>Create profile</strong> in the Configuration Profiles table.
          </Alert>
          <FormField
            label="Profile Name"
            description={createAbility.hint ?? 'Enter a unique name for this configuration profile'}
            errorText={saveAsVersionNameError}
          >
            <Input
              value={saveAsVersionName}
              onChange={({ detail }) => setSaveAsVersionName(detail.value)}
              placeholder="e.g., my-custom-config"
            />
          </FormField>
          <FormField
            label="Profile Description (Optional)"
            description="Optional description for this profile (max 200 characters)"
            errorText={saveAsVersionDescription && saveAsVersionDescription.length > 200 ? 'Description cannot exceed 200 characters' : ''}
          >
            <Input
              value={saveAsVersionDescription}
              onChange={({ detail }) => setSaveAsVersionDescription(detail.value)}
              placeholder="Enter a description for this profile..."
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showExportModal}
        onDismiss={() => setShowExportModal(false)}
        header="Export Configuration"
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowExportModal(false)}>
                Cancel
              </Button>
              <Button variant="primary" onClick={handleExport}>
                Export
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="l">
          <FormField label="File format">
            <RadioGroup
              value={exportFormat}
              onChange={({ detail }) => setExportFormat(detail.value)}
              items={[
                { value: 'json', label: 'JSON' },
                { value: 'yaml', label: 'YAML' },
              ]}
            />
          </FormField>
          <FormField label="File name">
            <Input
              value={exportFileName}
              onChange={({ detail }) => setExportFileName(detail.value)}
              placeholder={currentVersionName || 'configuration'}
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showPromptPreview}
        onDismiss={() => setShowPromptPreview(false)}
        size="max"
        header={intl.formatMessage(messages.previewPrompts)}
        footer={
          <Box float="right">
            <Button variant="primary" onClick={() => setShowPromptPreview(false)}>
              <FormattedMessage {...messages.previewPromptsClose} />
            </Button>
          </Box>
        }
      >
        {showPromptPreview && <PromptPreview formValues={formValues} />}
      </Modal>

      <Container
        header={
          <Header
            variant="h3"
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <ViewModeDropdown value={viewMode} modes={VIEW_MODES} onChange={setViewMode} />
                {viewMode === 'json' && (
                  <Button onClick={formatJson} iconName="file">
                    Format JSON
                  </Button>
                )}
                {viewMode === 'yaml' && (
                  <Button onClick={formatYaml} iconName="file">
                    Format YAML
                  </Button>
                )}
                <Button variant="normal" onClick={() => fetchConfiguration(currentVersionName)} loading={refreshing} iconName="refresh">
                  Refresh
                </Button>
                <Button
                  onClick={() => setShowPromptPreview(true)}
                  disabled={Object.keys(formValues).length === 0}
                  disabledReason={intl.formatMessage(messages.previewPromptsDisabledReason)}
                >
                  <FormattedMessage {...messages.previewPrompts} />
                </Button>
                {/* Secondary / less-frequent actions grouped into a single menu to keep the
                    action bar scannable. Disabled items carry a disabledReason tooltip. */}
                <ButtonDropdown
                  items={[
                    { id: 'export', text: 'Export…' },
                    {
                      id: 'revision-history',
                      text: 'Configuration revisions…',
                      disabled: !currentVersionName,
                      disabledReason: 'Open a configuration profile first',
                    },
                    // Both directions call syncBlueprints, which writes the profile, so a role
                    // that cannot write it is not offered them.
                    ...(isBdaConfigActive && canWrite
                      ? [
                          {
                            id: 'sync-from-bda',
                            text: intl.formatMessage(blueprintMessages.menuSyncFrom),
                            disabled: hasUnsavedChanges,
                            disabledReason: 'Save your changes first',
                          },
                          {
                            id: 'sync-to-bda',
                            text: intl.formatMessage(blueprintMessages.menuSyncTo),
                            disabled: hasUnsavedChanges,
                            disabledReason: 'Save your changes first',
                          },
                        ]
                      : []),
                    ...(createAbility.offered
                      ? [
                          {
                            id: 'save-as-version',
                            // Distinguished from the table's "Create profile", which
                            // copies a profile's last SAVED state; this one snapshots
                            // whatever is in the editor right now. Offered to an
                            // Admin and to an Author within their scope (#2366).
                            text: 'Save current edits as new profile…',
                            disabled: !createAbility.enabled || validationErrors.length > 0,
                            disabledReason: createAbility.enabled ? 'Resolve validation errors first' : createAbility.disabledReason,
                          },
                        ]
                      : []),
                    ...(canWrite
                      ? [
                          {
                            id: 'restore-default-all',
                            text: 'Restore default (All)',
                            disabled: currentVersionName === 'default',
                            disabledReason: STACK_MANAGED_DISABLED_REASON,
                          },
                        ]
                      : []),
                    ...(isAdmin
                      ? [
                          {
                            id: 'save-as-default',
                            text: 'Save as default…',
                            disabled: currentVersionName === 'default',
                            disabledReason: STACK_MANAGED_DISABLED_REASON,
                          },
                        ]
                      : []),
                  ]}
                  onItemClick={({ detail }) => {
                    switch (detail.id) {
                      case 'export':
                        setShowExportModal(true);
                        break;
                      case 'sync-from-bda':
                        setSyncFromBdaArnInput('');
                        setSyncFromBdaMode('replace');
                        setShowSyncFromBdaModal(true);
                        break;
                      case 'sync-to-bda':
                        setShowSyncToBdaConfirmModal(true);
                        break;
                      case 'revision-history':
                        setHistoryProfile(currentVersionName);
                        break;
                      case 'save-as-version':
                        setSaveAsVersionName(`${currentVersionName}-copy`);
                        setSaveAsVersionDescription(currentVersion?.description ? `${currentVersion.description} - copy` : '');
                        setShowSaveAsVersionModal(true);
                        break;
                      case 'restore-default-all':
                        setShowResetModal(true);
                        break;
                      case 'save-as-default':
                        setShowSaveAsDefaultModal(true);
                        break;
                      default:
                        break;
                    }
                  }}
                >
                  Actions
                </ButtonDropdown>
                {/* Save changes - hidden for read-only users, disabled on default or managed versions.
                    A title tooltip explains why it's disabled on stack-managed versions. */}
                {canWrite && (
                  <span title={saveChangesDisabledReason}>
                    <Button
                      variant="primary"
                      onClick={() => handleSave(false)}
                      loading={isSaving}
                      disabled={
                        !hasUnsavedChanges ||
                        validationErrors.length > 0 ||
                        currentVersionName === 'default' ||
                        currentVersion?.managed === true
                      }
                    >
                      Save changes
                    </Button>
                  </span>
                )}
              </SpaceBetween>
            }
          >
            <SpaceBetween direction="horizontal" size="xs">
              <span>
                Configuration: {currentVersionName}
                {currentVersion?.description ? ` - ${currentVersion.description}` : ''}
              </span>
              {currentVersion?.managed || currentVersionName === 'default' ? (
                <span title={BADGE_TOOLTIPS.managed}>
                  <Badge color="blue">Managed</Badge>
                </span>
              ) : (
                <span title={BADGE_TOOLTIPS.custom}>
                  <Badge color="grey">Custom</Badge>
                </span>
              )}
              {currentVersion?.isActive && (
                <span title={BADGE_TOOLTIPS.active}>
                  <Badge color="green">Active</Badge>
                </span>
              )}
            </SpaceBetween>
          </Header>
        }
      >
        <Form>
          {refreshing && (
            <Alert type="info" header="Syncing configuration...">
              <Box {...({ display: 'flex', alignItems: 'center' } as Record<string, unknown>)}>
                <Spinner size="normal" />
                <Box margin={{ left: 's' }}>Refreshing data from server</Box>
              </Box>
            </Alert>
          )}

          {(currentVersion?.managed === true || currentVersionName === 'default') && (
            <Alert
              type="warning"
              header="Read-only — Stack-managed configuration"
              action={
                createAbility.offered ? (
                  <Button
                    variant="normal"
                    disabled={!createAbility.enabled}
                    disabledReason={createAbility.disabledReason}
                    onClick={() => {
                      setSaveAsVersionName(`${currentVersionName}-copy`);
                      setSaveAsVersionDescription(currentVersion?.description ? `${currentVersion.description} - copy` : '');
                      setShowSaveAsVersionModal(true);
                    }}
                  >
                    Save as Profile
                  </Button>
                ) : undefined
              }
            >
              This configuration is managed by the stack and cannot be saved directly. It will be overwritten on stack updates. Use{' '}
              <strong>Save as Profile</strong> to create an editable copy.
            </Alert>
          )}

          {currentVersionName && currentVersion?.publishedRevision ? (
            <UnrecordedChangesAlert
              profileName={currentVersionName}
              publishedRevision={Number(currentVersion.publishedRevision)}
              profileMatchesPublished={profileMatchesPublished}
            />
          ) : null}

          {saveError && (
            <Alert type="error" dismissible onDismiss={() => setSaveError(null)} header="Error saving configuration">
              {saveError}
            </Alert>
          )}

          {syncSuccess && (
            <Alert
              type="success"
              dismissible
              onDismiss={() => {
                setSyncSuccess(false);
                setSyncSuccessMessage('');
              }}
              header={intl.formatMessage(blueprintMessages.syncSucceededHeader)}
            >
              {syncSuccessMessage}
            </Alert>
          )}

          {syncError && (
            <Alert
              type="error"
              dismissible
              onDismiss={() => setSyncError(null)}
              header={intl.formatMessage(blueprintMessages.syncErrorHeader)}
            >
              <SpaceBetween size="s">
                {syncError.includes('Failed to sync classes:') ? (
                  <div>
                    <div>The following document classes failed to synchronize:</div>
                    <ul style={{ marginTop: '8px', paddingLeft: '20px' }}>
                      {syncError
                        .replace('Failed to sync classes: ', '')
                        .split(', ')
                        .map((classError) => (
                          <li key={`sync-error-${classError.replace(/[^a-zA-Z0-9]/g, '-')}`} style={{ marginBottom: '4px' }}>
                            {classError}
                          </li>
                        ))}
                    </ul>
                  </div>
                ) : (
                  <div>{syncError}</div>
                )}
              </SpaceBetween>
            </Alert>
          )}

          {validationErrors.length > 0 && (
            <Alert type="warning" header="Validation errors">
              <ul>
                {validationErrors.map((e, index) => (
                  // eslint-disable-next-line react/no-array-index-key
                  <li key={index}>{e.message}</li>
                ))}
              </ul>
            </Alert>
          )}

          {/* Blueprint project status banner: the project and the service the profile selects. */}
          {isBdaConfigActive && currentVersion && (
            <>
              {bdaProjectCreating ? (
                <Alert type="info" header={intl.formatMessage(blueprintMessages.creatingHeader)}>
                  <Box variant="p">
                    <Spinner size="normal" />{' '}
                    <FormattedMessage {...blueprintMessages.creatingBody} values={{ service: selectedBlueprintServiceName }} />
                  </Box>
                </Alert>
              ) : currentVersion.bdaProjectArn ? (
                <Alert
                  type={currentVersion.bdaSyncStatus === 'needs-sync' ? 'warning' : 'info'}
                  header={intl.formatMessage(
                    currentVersion.bdaSyncStatus === 'needs-sync'
                      ? blueprintMessages.linkedNeedsSyncHeader
                      : blueprintMessages.linkedHeader,
                  )}
                >
                  <FormattedMessage {...blueprintMessages.linkedProject} values={{ service: selectedBlueprintServiceName }} />{' '}
                  <Box variant="code" display="inline" fontSize="body-s">
                    {currentVersion.bdaProjectArn as string}
                  </Box>
                  {currentVersion.bdaSyncStatus === 'needs-sync' ? (
                    <>
                      <br />
                      <br />
                      <FormattedMessage {...blueprintMessages.needsSyncBody} values={{ strong }} />
                    </>
                  ) : (
                    <>
                      {currentVersion.bdaSyncStatus && (
                        <>
                          {' '}
                          <FormattedMessage
                            {...blueprintMessages.syncStatus}
                            values={{ status: currentVersion.bdaSyncStatus as string, strong }}
                          />
                        </>
                      )}
                      {currentVersion.bdaLastSyncedAt && (
                        <>
                          {' '}
                          <FormattedMessage
                            {...blueprintMessages.lastSynced}
                            values={{ time: formatDateTime(new Date(currentVersion.bdaLastSyncedAt as string)) }}
                          />
                        </>
                      )}
                    </>
                  )}
                </Alert>
              ) : (
                <Alert type="warning" header={intl.formatMessage(blueprintMessages.noProjectHeader)}>
                  <FormattedMessage {...blueprintMessages.noProjectBody} values={{ service: selectedBlueprintServiceName, strong }} />
                </Alert>
              )}
            </>
          )}

          {hasUnsavedChanges && (
            <Alert
              type="info"
              action={
                <Button variant="normal" onClick={handleDiscardChanges} loading={refreshing}>
                  Discard changes
                </Button>
              }
            >
              {currentVersionName === 'default' || currentVersion?.managed === true ? (
                <>
                  You have unsaved changes to this stack-managed version, which can&rsquo;t be saved directly. Use{' '}
                  <strong>Save as Profile</strong> to keep them as an editable copy, or <strong>Discard changes</strong> to revert.
                </>
              ) : (
                <>
                  You have unsaved changes. Click <strong>Save changes</strong> to persist, or <strong>Discard changes</strong> to revert.
                </>
              )}
            </Alert>
          )}

          <Box padding="s">
            {viewMode === 'form' && (
              <SpaceBetween size="l">
                <ConfigBuilder
                  key={currentVersionName}
                  schema={{
                    ...schema,
                    properties: Object.fromEntries(Object.entries(schema?.properties || {}).filter(([key]) => key !== 'classes')),
                  }}
                  formValues={formValues}
                  defaultConfig={defaultConfig}
                  mergedConfig={mergedConfig}
                  isCustomized={isCustomized}
                  onResetToDefault={canEditProfile ? resetToDefault : null}
                  onChange={canEditProfile ? handleFormChange : undefined}
                  readOnly={!canEditProfile}
                  extractionSchema={extractionSchema}
                  currentVersionName={currentVersionName}
                  activeTabId={configBuilderActiveTab}
                  onTabChange={setConfigBuilderActiveTab}
                  showRuleSchema
                  showRoutingTab
                  routing={formValues.routing}
                  routingReadOnly={!isAdmin || !canEditProfile}
                  classes={formValues.classes}
                  policyClasses={formValues.policy_classes}
                  routingServerError={routingServerError}
                  onRoutingChange={(routing) => {
                    const updatedConfig = { ...formValues, routing };
                    setFormValues(updatedConfig);
                    setJsonContent(JSON.stringify(updatedConfig, null, 2));
                    try {
                      setYamlContent(yaml.dump(updatedConfig));
                    } catch (e) {
                      console.error('Error converting to YAML:', e);
                    }
                  }}
                  versionDescription={versionDescription}
                  onDescriptionChange={setVersionDescription}
                  onSchemaChange={(schemaData: unknown, isDirty: boolean) => {
                    setExtractionSchema(schemaData as unknown[] | null);
                    if (isDirty) {
                      const updatedConfig = { ...formValues };
                      // CRITICAL: Always set classes, even if empty array (to support wipe all functionality)
                      // Handle null (no classes) by setting empty array
                      if (schemaData === null) {
                        updatedConfig.classes = [];
                      } else if (Array.isArray(schemaData)) {
                        // Store as 'classes' field with JSON Schema content
                        updatedConfig.classes = schemaData;
                      }
                      setFormValues(updatedConfig);
                      setJsonContent(JSON.stringify(updatedConfig, null, 2));
                      try {
                        setYamlContent(yaml.dump(updatedConfig));
                      } catch (e) {
                        console.error('Error converting to YAML:', e);
                      }
                    }
                  }}
                  onSchemaValidate={(valid: boolean, errors: unknown[]) => {
                    if (!valid) {
                      setValidationErrors(
                        errors.map((e) => ({
                          message: `Document Schema: ${(e as Record<string, string>).path} - ${(e as Record<string, string>).message}`,
                        })),
                      );
                    } else {
                      setValidationErrors([]);
                    }
                  }}
                  ruleSchema={ruleSchema}
                  policyRuleFindings={policyRuleFindings}
                  highlightClassName={highlightClassName}
                  onRuleSchemaChange={(schemaData: unknown, isDirty: boolean) => {
                    setRuleSchema(schemaData as unknown[] | null);
                    if (isDirty) {
                      const updatedConfig = { ...formValues };
                      // CRITICAL: Always set policy_classes, even if empty array
                      if (schemaData === null) {
                        updatedConfig.policy_classes = [];
                      } else if (Array.isArray(schemaData)) {
                        // Store as 'policy_classes' field with JSON Schema content
                        updatedConfig.policy_classes = schemaData;
                      }
                      setFormValues(updatedConfig);
                      setJsonContent(JSON.stringify(updatedConfig, null, 2));
                      try {
                        setYamlContent(yaml.dump(updatedConfig));
                      } catch (e) {
                        console.error('Error converting to YAML:', e);
                      }
                    }
                  }}
                  onRuleSchemaValidate={(valid: boolean, errors: unknown[]) => {
                    if (!valid) {
                      setValidationErrors(
                        errors.map((e) => ({
                          message: intl.formatMessage(messages.policySchemaError, {
                            path: (e as Record<string, string>).path,
                            message: (e as Record<string, string>).message,
                          }),
                        })),
                      );
                    } else {
                      setValidationErrors([]);
                    }
                  }}
                />
              </SpaceBetween>
            )}

            {viewMode === 'json' && (
              <Editor
                height="70vh"
                defaultLanguage="json"
                value={jsonContent}
                onChange={canEditProfile ? handleJsonEditorChange : undefined}
                onMount={handleEditorDidMount}
                options={{
                  minimap: { enabled: false },
                  formatOnPaste: true,
                  formatOnType: true,
                  automaticLayout: true,
                  scrollBeyondLastLine: false,
                  folding: true,
                  lineNumbers: 'on',
                  renderLineHighlight: 'all',
                  tabSize: 2,
                  readOnly: !canEditProfile,
                }}
              />
            )}

            {viewMode === 'yaml' && (
              <Box>
                <Editor
                  height="70vh"
                  defaultLanguage="yaml"
                  value={yamlContent}
                  onChange={canEditProfile ? handleYamlEditorChange : undefined}
                  onMount={handleEditorDidMount}
                  options={{
                    minimap: { enabled: false },
                    formatOnPaste: true,
                    formatOnType: true,
                    automaticLayout: true,
                    scrollBeyondLastLine: false,
                    folding: true,
                    lineNumbers: 'on',
                    renderLineHighlight: 'all',
                    tabSize: 2,
                    readOnly: !canEditProfile,
                  }}
                />
              </Box>
            )}
          </Box>
        </Form>
      </Container>

      {/* Both sync dialogs send syncBlueprints, which the API admits for a role that can write
          the profile only; the menu items that open them are gated the same way. */}
      {canWrite && (
        <>
          <BdaSyncConfirmModal
            visible={showSyncToBdaConfirmModal}
            purpose="sync"
            profileName={currentVersionName}
            linkedProjectArn={(currentVersion?.bdaProjectArn as string | undefined) ?? null}
            service={selectedBlueprintService}
            loading={syncingDirection === 'idp_to_bda'}
            onDismiss={() => setShowSyncToBdaConfirmModal(false)}
            onConfirm={(arn) => {
              setShowSyncToBdaConfirmModal(false);
              void handleSyncBdaIdp('idp_to_bda', arn);
            }}
          />

          {/* Sync blueprints from project — choose the mode and optionally give an ARN */}
          <Modal
            visible={showSyncFromBdaModal}
            onDismiss={() => {
              setShowSyncFromBdaModal(false);
              setSyncFromBdaArnInput('');
              setSyncFromBdaMode('replace');
            }}
            header={intl.formatMessage(blueprintMessages.fromHeader)}
            footer={
              <Box float="right">
                <SpaceBetween direction="horizontal" size="xs">
                  <Button
                    variant="link"
                    onClick={() => {
                      setShowSyncFromBdaModal(false);
                      setSyncFromBdaArnInput('');
                      setSyncFromBdaMode('replace');
                    }}
                  >
                    <FormattedMessage {...blueprintMessages.fromCancel} />
                  </Button>
                  <Button
                    variant="primary"
                    onClick={() => {
                      setShowSyncFromBdaModal(false);
                      const arnToUse = syncFromBdaArnInput.trim() || (currentVersion?.bdaProjectArn as string) || '';
                      handleSyncBdaIdp('bda_to_idp', arnToUse, syncFromBdaMode);
                      setSyncFromBdaArnInput('');
                      setSyncFromBdaMode('replace');
                    }}
                    loading={syncingDirection === 'bda_to_idp'}
                    disabled={!currentVersion?.bdaProjectArn && (!syncFromBdaArnInput.trim() || !syncFromBdaArnInput.startsWith('arn:aws'))}
                  >
                    <FormattedMessage {...blueprintMessages.fromConfirm} />
                  </Button>
                </SpaceBetween>
              </Box>
            }
          >
            <SpaceBetween size="m">
              {syncFromBdaMode === 'replace' && (
                <Alert type="warning">
                  <FormattedMessage {...blueprintMessages.fromReplaceWarning} values={{ strong }} />
                </Alert>
              )}
              <FormField
                label={intl.formatMessage(blueprintMessages.fromModeLabel)}
                description={intl.formatMessage(blueprintMessages.fromModeDescription)}
              >
                <RadioGroup
                  value={syncFromBdaMode}
                  onChange={({ detail }) => setSyncFromBdaMode(detail.value)}
                  items={[
                    {
                      value: 'replace',
                      label: intl.formatMessage(blueprintMessages.fromReplaceLabel),
                      description: intl.formatMessage(blueprintMessages.fromReplaceDescription),
                    },
                    {
                      value: 'merge',
                      label: intl.formatMessage(blueprintMessages.fromMergeLabel),
                      description: intl.formatMessage(blueprintMessages.fromMergeDescription),
                    },
                  ]}
                />
              </FormField>
              {!currentVersion?.bdaProjectArn && (
                <Box>
                  <FormattedMessage {...blueprintMessages.fromNoLinkedProject} values={{ service: selectedBlueprintServiceName }} />
                </Box>
              )}
              {Boolean(currentVersion?.bdaProjectArn) && (
                <Box>
                  <FormattedMessage
                    {...blueprintMessages.fromLinkedProject}
                    values={{ arn: currentVersion?.bdaProjectArn as string, code: inlineCode }}
                  />
                </Box>
              )}
              <FormField
                label={intl.formatMessage(blueprintMessages.fromArnLabel)}
                description={
                  currentVersion?.bdaProjectArn
                    ? intl.formatMessage(blueprintMessages.fromArnOptional)
                    : intl.formatMessage(blueprintMessages.fromArnRequired, { service: selectedBlueprintServiceName })
                }
                errorText={syncFromBdaArnInput && !syncFromBdaArnInput.startsWith('arn:aws') ? projectArnInvalid(intl) : ''}
              >
                <Input
                  value={syncFromBdaArnInput}
                  onChange={({ detail }) => setSyncFromBdaArnInput(detail.value)}
                  placeholder={projectArnPlaceholder(selectedBlueprintService, intl)}
                />
              </FormField>
            </SpaceBetween>
          </Modal>
        </>
      )}
    </SpaceBetween>
  );
};

export default ConfigurationLayout;
