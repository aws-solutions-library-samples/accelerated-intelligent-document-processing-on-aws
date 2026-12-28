// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useState, useEffect, useMemo } from 'react';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageDescriptor,
  type MessageTag,
  type NoMessageValues,
  type TypedMessageDescriptor,
} from 'react-intl';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  Alert,
  Spinner,
  Form,
  ExpandableSection,
  Table,
  Input,
  Modal,
  FormField,
  RadioGroup,
} from '@cloudscape-design/components';
import Editor from '@monaco-editor/react';

import yaml from 'js-yaml';
import usePricing from '../../hooks/use-pricing';
import { getErrorMessage } from '../../utils/errorUtils';
import { getJsonValidationError } from '../common/utilities';
import useUserRole from '../../hooks/use-user-role';
import { defaultUnitPriceLookup, hasPricingCustomizations, pricesDiffer } from './pricing-customizations';
import { findInvalidPrices, parsePrice } from './price-format';
import ViewModeDropdown, { type ViewMode } from '../common/ViewModeDropdown';

/** The views this page offers in its view switch; the first is the default. */
const VIEW_MODES: readonly ViewMode[] = ['form', 'json', 'yaml'];

const messages = defineMessages<{
  invalidPrice: NoMessageValues;
  invalidPriceItem: { readonly apiName: string; readonly unitName: string; readonly price: string };
  invalidPricesHeader: NoMessageValues;
  cannotSaveInvalidPrices: { readonly count: number };
  defaultUnitsAlwaysApply: NoMessageValues;
  deleteUnit: NoMessageValues;
  deleteDefaultUnitDisabledReason: NoMessageValues;
  restoreDefaultPrice: NoMessageValues;
  restoreDefaultPriceDisabledReason: NoMessageValues;
  title: NoMessageValues;
  loading: NoMessageValues;
  loadErrorHeader: NoMessageValues;
  retry: NoMessageValues;
  unavailableHeader: NoMessageValues;
  unavailableBody: NoMessageValues;
  addModalHeader: NoMessageValues;
  cancel: NoMessageValues;
  add: NoMessageValues;
  serviceNameLabel: NoMessageValues;
  serviceNameDescription: NoMessageValues;
  serviceNamePlaceholder: NoMessageValues;
  unitsLabel: NoMessageValues;
  unitsDescription: NoMessageValues;
  unitNamePlaceholder: NoMessageValues;
  unitNameAria: NoMessageValues;
  unitPricePlaceholder: NoMessageValues;
  unitPriceAria: NoMessageValues;
  removeUnit: NoMessageValues;
  addUnit: NoMessageValues;
  restoreModalHeader: NoMessageValues;
  restoreConfirm: NoMessageValues;
  restoreBody: NoMessageValues;
  exportModalHeader: NoMessageValues;
  exportConfirm: NoMessageValues;
  fileFormat: NoMessageValues;
  fileName: NoMessageValues;
  pageDescription: { readonly strong: MessageTag; readonly bedrockLink: MessageTag; readonly textractLink: MessageTag };
  export: NoMessageValues;
  import: NoMessageValues;
  addService: NoMessageValues;
  restoreAll: NoMessageValues;
  save: NoMessageValues;
  headingAdmin: NoMessageValues;
  headingViewer: NoMessageValues;
  syncingHeader: NoMessageValues;
  syncingBody: NoMessageValues;
  savedHeader: NoMessageValues;
  savedBody: NoMessageValues;
  saveErrorHeader: NoMessageValues;
  importErrorHeader: NoMessageValues;
  validationHeader: NoMessageValues;
  noDataHeader: NoMessageValues;
  noDataBody: NoMessageValues;
  sectionHeader: { readonly service: string };
  colService: NoMessageValues;
  colUnit: NoMessageValues;
  colPrice: NoMessageValues;
  colActions: NoMessageValues;
  yamlConvertFailed: NoMessageValues;
  invalidJson: { readonly error: string };
  invalidYaml: { readonly error: string };
  cannotSaveValidation: NoMessageValues;
  saveFailed: NoMessageValues;
  restoreFailed: NoMessageValues;
  errorDetail: { readonly error: string };
  exportFailed: { readonly error: string };
  invalidFileFormat: NoMessageValues;
  importFailed: { readonly error: string };
}>({
  invalidPrice: {
    id: 'pricing.layout.invalidPrice',
    defaultMessage: 'Enter a non-negative decimal number with no spaces, such as 0.0015 or 6.0E-8.',
    description: 'Inline error under a price field on the Pricing page when the value is not a valid price.',
  },
  invalidPriceItem: {
    id: 'pricing.layout.invalidPriceItem',
    defaultMessage:
      '{apiName} / {unitName}: "{price}" is not a valid price. Use a non-negative decimal number with no spaces, such as 0.0015 or 6.0E-8.',
    description:
      'One line in the list of invalid prices on the Pricing page. {apiName} is the service/API name, {unitName} the unit name, {price} the value as typed.',
  },
  invalidPricesHeader: {
    id: 'pricing.layout.invalidPricesHeader',
    defaultMessage: 'Invalid prices',
    description: 'Header of the warning that lists every price on the Pricing page that cannot be saved.',
  },
  cannotSaveInvalidPrices: {
    id: 'pricing.layout.cannotSaveInvalidPrices',
    defaultMessage:
      'Cannot save: {count, plural, one {# price is} other {# prices are}} not valid. Correct the prices listed under Invalid prices and save again.',
    description: 'Error shown when Save changes is chosen on the Pricing page while some prices are invalid. {count} is how many.',
  },
  defaultUnitsAlwaysApply: {
    id: 'pricing.layout.defaultUnitsAlwaysApply',
    defaultMessage:
      'Your saved prices are applied over the default prices, so a default unit cannot be deleted. To make a default unit cost nothing, set its price to 0. To undo a change to a default unit, choose Restore default price on its row.',
    description:
      'Note above the pricing tables on the Pricing page: default units cannot be deleted because saved prices are merged over the defaults per unit; explains how to zero or restore one instead.',
  },
  deleteUnit: {
    id: 'pricing.layout.deleteUnit',
    defaultMessage: 'Delete unit',
    description: 'Accessible label of the icon button that deletes one pricing unit row on the Pricing page.',
  },
  deleteDefaultUnitDisabledReason: {
    id: 'pricing.layout.deleteDefaultUnitDisabledReason',
    defaultMessage:
      'This unit is in the default price list, so it cannot be deleted: it would come back at its default price after you save and reload. Set its price to 0 to make it cost nothing.',
    description: 'Tooltip on the disabled Delete unit button of a default pricing row on the Pricing page, explaining why it is disabled.',
  },
  restoreDefaultPrice: {
    id: 'pricing.layout.restoreDefaultPrice',
    defaultMessage: 'Restore default price',
    description: 'Accessible label of the icon button that sets one default pricing unit back to its default price on the Pricing page.',
  },
  restoreDefaultPriceDisabledReason: {
    id: 'pricing.layout.restoreDefaultPriceDisabledReason',
    defaultMessage: 'This unit already has its default price.',
    description: 'Tooltip on the disabled Restore default price button of a pricing row whose price equals the default.',
  },
  title: {
    id: 'pricing.layout.title',
    defaultMessage: 'Pricing',
    description: 'Heading of the Pricing page while it loads, or when it failed to load.',
  },
  loading: {
    id: 'pricing.layout.loading',
    defaultMessage: 'Loading pricing data...',
    description: 'Text under the spinner on the Pricing page while the prices load.',
  },
  loadErrorHeader: {
    id: 'pricing.layout.loadErrorHeader',
    defaultMessage: 'Error loading pricing',
    description: 'Header of the error alert on the Pricing page when the prices could not be loaded. The reason follows it.',
  },
  retry: {
    id: 'pricing.layout.retry',
    defaultMessage: 'Retry',
    description: 'Button in the error alerts of the Pricing page that loads the prices again. Short.',
  },
  unavailableHeader: {
    id: 'pricing.layout.unavailableHeader',
    defaultMessage: 'Pricing not available',
    description: 'Header of the error alert on the Pricing page when the server returned no prices.',
  },
  unavailableBody: {
    id: 'pricing.layout.unavailableBody',
    defaultMessage: 'Unable to load pricing data.',
    description: 'Text of the error alert on the Pricing page when the server returned no prices.',
  },
  addModalHeader: {
    id: 'pricing.layout.addModalHeader',
    defaultMessage: 'Add Service/API Pricing',
    description: 'Title of the dialog on the Pricing page that adds prices for a new service or API.',
  },
  cancel: {
    id: 'pricing.layout.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes a dialog on the Pricing page (add, restore, export) without acting. Short.',
  },
  add: {
    id: 'pricing.layout.add',
    defaultMessage: 'Add',
    description: 'Button of the Add Service/API Pricing dialog that adds the service to the table. Short.',
  },
  serviceNameLabel: {
    id: 'pricing.layout.serviceNameLabel',
    defaultMessage: 'Service/API Name',
    description: 'Field label in the Add Service/API Pricing dialog for the name of the service or API being priced.',
  },
  serviceNameDescription: {
    id: 'pricing.layout.serviceNameDescription',
    defaultMessage: "Enter the full path (e.g., 'textract/detect_document_text' or 'bedrock/us.amazon.nova-lite-v1:0')",
    description: 'Help text under the Service/API Name field. The two paths in quotes are examples and stay as they are.',
  },
  serviceNamePlaceholder: {
    id: 'pricing.layout.serviceNamePlaceholder',
    defaultMessage: 'service/api-name',
    description:
      'Placeholder of the Service/API Name field: the shape of the name, a service, a slash and an API or model. Keep the slash.',
  },
  unitsLabel: {
    id: 'pricing.layout.unitsLabel',
    defaultMessage: 'Pricing Units',
    description: 'Field label in the Add Service/API Pricing dialog above the list of units (what is priced) and their prices.',
  },
  unitsDescription: {
    id: 'pricing.layout.unitsDescription',
    defaultMessage: 'Add unit types and their prices',
    description: 'Help text under the Pricing Units label in the Add Service/API Pricing dialog.',
  },
  unitNamePlaceholder: {
    id: 'pricing.layout.unitNamePlaceholder',
    defaultMessage: 'Unit name (e.g., pages, inputTokens)',
    description:
      'Placeholder of a unit name field in the Add Service/API Pricing dialog. pages and inputTokens are the stored unit codes and stay as they are.',
  },
  unitNameAria: {
    id: 'pricing.layout.unitNameAria',
    defaultMessage: 'Unit name',
    description: 'Screen-reader name of a unit name field in the Add Service/API Pricing dialog.',
  },
  unitPricePlaceholder: {
    id: 'pricing.layout.unitPricePlaceholder',
    defaultMessage: 'Price (e.g., 0.0015, 6.0E-8)',
    description:
      'Placeholder of a unit price field in the Add Service/API Pricing dialog. The numbers are examples, in the form the field accepts.',
  },
  unitPriceAria: {
    id: 'pricing.layout.unitPriceAria',
    defaultMessage: 'Unit price',
    description: 'Screen-reader name of a unit price field in the Add Service/API Pricing dialog.',
  },
  removeUnit: {
    id: 'pricing.layout.removeUnit',
    defaultMessage: 'Remove unit',
    description: 'Screen-reader name of the icon button that removes a unit row from the Add Service/API Pricing dialog.',
  },
  addUnit: {
    id: 'pricing.layout.addUnit',
    defaultMessage: 'Add unit',
    description: 'Button of the Add Service/API Pricing dialog that adds another unit row. Short.',
  },
  restoreModalHeader: {
    id: 'pricing.layout.restoreModalHeader',
    defaultMessage: 'Restore All Pricing to Default',
    description: 'Title of the confirmation dialog that restores every price to its default.',
  },
  restoreConfirm: {
    id: 'pricing.layout.restoreConfirm',
    defaultMessage: 'Restore Defaults',
    description: 'Confirm button of the restore-to-default dialog on the Pricing page. Short.',
  },
  restoreBody: {
    id: 'pricing.layout.restoreBody',
    defaultMessage:
      'Are you sure you want to restore all pricing values to their default settings? This will discard all custom pricing changes.',
    description: 'Question in the restore-to-default dialog on the Pricing page.',
  },
  exportModalHeader: {
    id: 'pricing.layout.exportModalHeader',
    defaultMessage: 'Export Pricing',
    description: 'Title of the dialog on the Pricing page that downloads the prices as a file.',
  },
  exportConfirm: {
    id: 'pricing.layout.exportConfirm',
    defaultMessage: 'Export',
    description: 'Button of the Export Pricing dialog that downloads the file. Short.',
  },
  fileFormat: {
    id: 'pricing.layout.fileFormat',
    defaultMessage: 'File format',
    description: 'Field label in the Export Pricing dialog for the choice between JSON and YAML.',
  },
  fileName: {
    id: 'pricing.layout.fileName',
    defaultMessage: 'File name',
    description: 'Field label in the Export Pricing dialog for the name of the downloaded file, without its extension.',
  },
  pageDescription: {
    id: 'pricing.layout.pageDescription',
    defaultMessage:
      'Configure pricing for AWS services used in document processing. <strong>Note:</strong> These are estimated prices and may be outdated. Always verify current pricing for the relevant service (e.g., <bedrockLink>AWS Bedrock Pricing</bedrockLink>, <textractLink>AWS Textract Pricing</textractLink>).',
    description:
      'Explanation under the heading of the Pricing page. <strong> shows its text in bold. <bedrockLink> and <textractLink> are links to the AWS pricing pages of Amazon Bedrock and Amazon Textract: keep each tag around the link text.',
  },
  export: {
    id: 'pricing.layout.export',
    defaultMessage: 'Export',
    description: 'Button above the pricing tables that opens the export dialog. Short.',
  },
  import: {
    id: 'pricing.layout.import',
    defaultMessage: 'Import',
    description: 'Button above the pricing tables (administrators) that loads the prices from a JSON or YAML file. Short.',
  },
  addService: {
    id: 'pricing.layout.addService',
    defaultMessage: 'Add Service/API',
    description: 'Button above the pricing tables (administrators) that opens the dialog to add a service or API. Short.',
  },
  restoreAll: {
    id: 'pricing.layout.restoreAll',
    defaultMessage: 'Restore default (All)',
    description: 'Button above the pricing tables (administrators) that restores every price to its default. Short.',
  },
  save: {
    id: 'pricing.layout.save',
    defaultMessage: 'Save changes',
    description: 'Button above the pricing tables (administrators) that saves the prices. Short.',
  },
  headingAdmin: {
    id: 'pricing.layout.headingAdmin',
    defaultMessage: 'Pricing Configuration',
    description: 'Heading of the Pricing page for an administrator, who can edit.',
  },
  headingViewer: {
    id: 'pricing.layout.headingViewer',
    defaultMessage: 'View Pricing',
    description: 'Heading of the Pricing page for a user who can only read.',
  },
  syncingHeader: {
    id: 'pricing.layout.syncingHeader',
    defaultMessage: 'Syncing pricing...',
    description: 'Header of the information alert shown while the Pricing page reloads in the background.',
  },
  syncingBody: {
    id: 'pricing.layout.syncingBody',
    defaultMessage: 'Refreshing data from server',
    description: 'Text next to the spinner in the information alert shown while the Pricing page reloads.',
  },
  savedHeader: {
    id: 'pricing.layout.savedHeader',
    defaultMessage: 'Pricing saved successfully',
    description: 'Header of the success alert shown after the prices are saved or restored.',
  },
  savedBody: {
    id: 'pricing.layout.savedBody',
    defaultMessage: 'Your pricing changes have been saved.',
    description: 'Text of the success alert shown after the prices are saved or restored.',
  },
  saveErrorHeader: {
    id: 'pricing.layout.saveErrorHeader',
    defaultMessage: 'Error saving pricing',
    description: 'Header of the error alert on the Pricing page when saving, restoring or exporting failed. The reason follows it.',
  },
  importErrorHeader: {
    id: 'pricing.layout.importErrorHeader',
    defaultMessage: 'Import error',
    description: 'Header of the error alert on the Pricing page when importing a file failed. The reason follows it.',
  },
  validationHeader: {
    id: 'pricing.layout.validationHeader',
    defaultMessage: 'Validation errors',
    description: 'Header of the warning alert on the Pricing page that lists why the JSON or YAML text cannot be read.',
  },
  noDataHeader: {
    id: 'pricing.layout.noDataHeader',
    defaultMessage: 'No pricing data configured',
    description:
      'Header of the information alert shown instead of the tables when there is no pricing, and the text of a service section that has no rows.',
  },
  noDataBody: {
    id: 'pricing.layout.noDataBody',
    defaultMessage: 'No pricing data has been loaded. Click "Add Service/API" to add pricing entries manually.',
    description:
      'Text of the information alert shown when there is no pricing. "Add Service/API" names the button above the tables: keep it identical to that button.',
  },
  sectionHeader: {
    id: 'pricing.layout.sectionHeader',
    defaultMessage: '{service} Pricing',
    description:
      'Header of a collapsible section of the Pricing page, one per service. {service} is the service name, for example Amazon Bedrock, AWS Lambda. Service names are products and stay as they are.',
  },
  colService: {
    id: 'pricing.layout.colService',
    defaultMessage: 'Service / API',
    description: 'Column header of the pricing tables: the name of the API or model that is priced.',
  },
  colUnit: {
    id: 'pricing.layout.colUnit',
    defaultMessage: 'Unit',
    description: 'Column header of the pricing tables: what is priced, for example input tokens or pages.',
  },
  colPrice: {
    id: 'pricing.layout.colPrice',
    defaultMessage: 'Price ($)',
    description: 'Column header of the pricing tables: the price of one unit, in US dollars.',
  },
  colActions: {
    id: 'pricing.layout.colActions',
    defaultMessage: 'Actions',
    description: 'Column header of the pricing tables: the restore default price and delete buttons of each row.',
  },
  yamlConvertFailed: {
    id: 'pricing.layout.yamlConvertFailed',
    defaultMessage: '# Error converting to YAML',
    description:
      'Text placed in the YAML editor when the prices could not be converted to YAML. It starts with # because that makes it a comment in YAML: keep the #.',
  },
  invalidJson: {
    id: 'pricing.layout.invalidJson',
    defaultMessage: 'Invalid JSON: {error}',
    description:
      'Item of the Validation errors alert when the JSON text cannot be read. {error} is the parser message, in English, for example "Unexpected token } in JSON at position 12".',
  },
  invalidYaml: {
    id: 'pricing.layout.invalidYaml',
    defaultMessage: 'Invalid YAML: {error}',
    description: 'Item of the Validation errors alert when the YAML text cannot be read. {error} is the parser message, in English.',
  },
  cannotSaveValidation: {
    id: 'pricing.layout.cannotSaveValidation',
    defaultMessage: 'Cannot save: Pricing contains validation errors',
    description: 'Error under the Error saving pricing header when the JSON or YAML text cannot be read.',
  },
  saveFailed: {
    id: 'pricing.layout.saveFailed',
    defaultMessage: 'Failed to save pricing. Please try again.',
    description: 'Error under the Error saving pricing header when the server did not save the prices.',
  },
  restoreFailed: {
    id: 'pricing.layout.restoreFailed',
    defaultMessage: 'Failed to restore default pricing. Please try again.',
    description: 'Error under the Error saving pricing header when the server did not restore the defaults.',
  },
  errorDetail: {
    id: 'pricing.layout.errorDetail',
    defaultMessage: 'Error: {error}',
    description: 'Error under the Error saving pricing header. {error} is the technical message of an unexpected failure, in English.',
  },
  exportFailed: {
    id: 'pricing.layout.exportFailed',
    defaultMessage: 'Export failed: {error}',
    description:
      'Error under the Error saving pricing header when the export file could not be made. {error} is the technical message, in English.',
  },
  invalidFileFormat: {
    id: 'pricing.layout.invalidFileFormat',
    defaultMessage: 'Invalid pricing file format',
    description: 'Error under the Import error header when the file does not hold pricing data.',
  },
  importFailed: {
    id: 'pricing.layout.importFailed',
    defaultMessage: 'Import failed: {error}',
    description: 'Error under the Import error header when the file could not be read. {error} is the parser message, in English.',
  },
});

/**
 * What the YAML view holds when the prices cannot be written as YAML. The view words it at render
 * (`yamlConvertFailed`), so the note is in the language chosen now, not the one it was set in.
 */
const YAML_CONVERT_FAILED = '\u0000yaml-convert-failed';

const unitMessages = defineMessages<{
  inputTokens: NoMessageValues;
  outputTokens: NoMessageValues;
  cacheReadInputTokens: NoMessageValues;
  cacheWriteInputTokens: NoMessageValues;
  pages: NoMessageValues;
  requests: NoMessageValues;
  gbSeconds: NoMessageValues;
  documents: NoMessageValues;
}>({
  inputTokens: {
    id: 'pricing.units.inputTokens',
    defaultMessage: 'inputTokens',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: tokens sent to a model. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  outputTokens: {
    id: 'pricing.units.outputTokens',
    defaultMessage: 'outputTokens',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: tokens a model produced. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  cacheReadInputTokens: {
    id: 'pricing.units.cacheReadInputTokens',
    defaultMessage: 'cacheReadInputTokens',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: input tokens read from the prompt cache. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  cacheWriteInputTokens: {
    id: 'pricing.units.cacheWriteInputTokens',
    defaultMessage: 'cacheWriteInputTokens',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: input tokens written to the prompt cache. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  pages: {
    id: 'pricing.units.pages',
    defaultMessage: 'pages',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: pages of a document. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  requests: {
    id: 'pricing.units.requests',
    defaultMessage: 'requests',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: service requests. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  gbSeconds: {
    id: 'pricing.units.gbSeconds',
    defaultMessage: 'gb_seconds',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: gigabyte-seconds of compute. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
  documents: {
    id: 'pricing.units.documents',
    defaultMessage: 'documents',
    description:
      'Name of a pricing unit in the Unit column of the Pricing page: whole documents. English shows the stored value; a translation may spell it out. The stored value does not change.',
  },
});

/** The label of each stored unit code. A code not listed shows as stored. */
const UNIT_MESSAGES: Record<string, TypedMessageDescriptor<NoMessageValues>> = {
  inputTokens: unitMessages.inputTokens,
  outputTokens: unitMessages.outputTokens,
  cacheReadInputTokens: unitMessages.cacheReadInputTokens,
  cacheWriteInputTokens: unitMessages.cacheWriteInputTokens,
  pages: unitMessages.pages,
  requests: unitMessages.requests,
  gb_seconds: unitMessages.gbSeconds,
  documents: unitMessages.documents,
};

// Own keys only: a unit name is the user's, and `constructor` would otherwise read an inherited member.
const unitLabel = (intl: IntlShape, code: string): string =>
  Object.hasOwn(UNIT_MESSAGES, code) ? intl.formatMessage(UNIT_MESSAGES[code]) : code;

/**
 * A message the page keeps as data and turns into text while it renders, so it follows a
 * language switch. A message formatted when the click happened would stay in the old language.
 */
interface Notice {
  message: MessageDescriptor;
  values?: Record<string, string | number>;
  /** The error `{error}` shows, worded while the page renders: a JSON parser's error when `json`, else any other. */
  cause?: unknown;
  json?: boolean;
}

const notice = (message: MessageDescriptor, values?: Record<string, string | number>): Notice => ({ message, values });

const noticeFor = (message: MessageDescriptor, cause: unknown, json = false): Notice => ({ message, cause, json });

/** Product names: shown as they are in every language. */
const SERVICE_DISPLAY_NAMES: Record<string, string> = {
  textract: 'Amazon Textract',
  bedrock: 'Amazon Bedrock',
  bda: 'Amazon BDA',
  sagemaker: 'Amazon SageMaker',
  lambda: 'AWS Lambda',
};

interface PricingUnit {
  name: string;
  price: string;
}

interface PricingEntry {
  name: string;
  units: PricingUnit[];
}

interface PricingFormValues {
  pricing: PricingEntry[];
}

/** A JSON or YAML text the page could not read; `detail` is the parser's own English message. */
interface ValidationError {
  format: 'json' | 'yaml';
  detail: string;
}

interface PricingTableItem {
  apiName: string;
  displayName: string;
  unitName: string;
  price: string;
}

const PricingLayout = (): React.JSX.Element => {
  const { pricing, defaultPricing, loading, refreshing, error, updatePricing, fetchPricing, restoreDefaultPricing } = usePricing();
  const { isAdmin } = useUserRole();
  const intl = useIntl();
  const showNotice = (n: Notice): string =>
    intl.formatMessage(
      n.message,
      'cause' in n
        ? { ...n.values, error: n.json ? getJsonValidationError(n.cause as Error, intl) : getErrorMessage(n.cause, intl) }
        : n.values,
    );

  const [formValues, setFormValues] = useState<PricingFormValues>({ pricing: [] });
  const [jsonContent, setJsonContent] = useState('');
  const [yamlContent, setYamlContent] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [saveError, setSaveError] = useState<Notice | null>(null);
  const [validationErrors, setValidationErrors] = useState<ValidationError[]>([]);
  const [viewMode, setViewMode] = useState<ViewMode>('form');
  const [showExportModal, setShowExportModal] = useState(false);
  const [exportFormat, setExportFormat] = useState('json');
  const [exportFileName, setExportFileName] = useState('pricing');
  const [importError, setImportError] = useState<Notice | null>(null);
  const [showRestoreModal, setShowRestoreModal] = useState(false);
  const [isRestoring, setIsRestoring] = useState(false);
  const [showAddServiceModal, setShowAddServiceModal] = useState(false);
  const [newServiceName, setNewServiceName] = useState('');
  const [newServiceUnits, setNewServiceUnits] = useState<{ name: string; price: string }[]>([{ name: '', price: '' }]);

  // Service display order (Amazon services first, then AWS Lambda last, then alphabetically)
  const serviceDisplayOrder: Record<string, number> = {
    textract: 1,
    bedrock: 2,
    bda: 3,
    sagemaker: 4,
    lambda: 5,
  };

  // Get display name for a service
  const getServiceDisplayName = (service: string): string => {
    // Own keys only: a service name is the user's, and `constructor` or `toString`
    // would otherwise read the inherited member as a display name.
    return Object.hasOwn(SERVICE_DISPLAY_NAMES, service)
      ? SERVICE_DISPLAY_NAMES[service]
      : service.charAt(0).toUpperCase() + service.slice(1);
  };

  // Group pricing entries by service (extracted from name before "/")
  const groupPricingByService = (pricingArray: PricingEntry[]): Record<string, PricingEntry[]> => {
    if (!Array.isArray(pricingArray)) return {};

    // A null-prototype record, because the service name is the user's: on a plain
    // object a service named `constructor`, `toString` or `__proto__` reads the
    // inherited member, and `.push` on it throws and takes the whole page down.
    const grouped: Record<string, PricingEntry[]> = Object.create(null) as Record<string, PricingEntry[]>;
    pricingArray.forEach((entry) => {
      if (entry.name && entry.name.includes('/')) {
        const [service] = entry.name.split('/');
        if (!Object.prototype.hasOwnProperty.call(grouped, service)) {
          grouped[service] = [];
        }
        grouped[service].push(entry);
      }
    });
    return grouped;
  };

  // Initialize form values from pricing
  useEffect(() => {
    if (pricing) {
      console.log('Setting form values from pricing:', pricing);
      const formData = JSON.parse(JSON.stringify(pricing));
      setFormValues(formData);

      const jsonString = JSON.stringify(pricing, null, 2);
      setJsonContent(jsonString);

      try {
        const yamlString = yaml.dump(pricing);
        setYamlContent(yamlString);
      } catch (e) {
        console.error('Error converting to YAML:', e);
        setYamlContent(YAML_CONVERT_FAILED);
      }
    }
  }, [pricing]);

  // The shipped default price of a unit, or undefined for a custom unit
  // (see pricing-customizations.ts)
  const defaultPriceOf = useMemo(() => defaultUnitPriceLookup(defaultPricing), [defaultPricing]);

  // Prices the backend would refuse to save (see price-format.ts)
  const invalidPrices = useMemo(() => findInvalidPrices(formValues), [formValues]);

  // Check if the table differs from the defaults (see pricing-customizations.ts)
  const hasCustomizations = (): boolean => hasPricingCustomizations(formValues, defaultPricing);

  // Handle changes in the JSON editor
  const handleJsonEditorChange = (value: string | undefined): void => {
    setJsonContent(value ?? '');
    try {
      const parsedValue = JSON.parse(value ?? '');
      setFormValues(parsedValue);

      try {
        const yamlString = yaml.dump(parsedValue);
        setYamlContent(yamlString);
      } catch (yamlErr) {
        console.error('Error converting to YAML:', yamlErr);
      }

      setValidationErrors([]);
    } catch (e) {
      setValidationErrors([{ format: 'json', detail: (e as Error).message }]);
    }
  };

  // Handle changes in the YAML editor
  const handleYamlEditorChange = (value: string | undefined): void => {
    setYamlContent(value ?? '');
    try {
      const parsedValue = yaml.load(value ?? '') as PricingFormValues;
      setFormValues(parsedValue);

      try {
        const jsonString = JSON.stringify(parsedValue, null, 2);
        setJsonContent(jsonString);
      } catch (jsonErr) {
        console.error('Error converting to JSON:', jsonErr);
      }

      setValidationErrors([]);
    } catch (e) {
      setValidationErrors([{ format: 'yaml', detail: (e as Error).message }]);
    }
  };

  const handleSave = async () => {
    if (validationErrors.length > 0) {
      setSaveError(notice(messages.cannotSaveValidation));
      return;
    }
    if (invalidPrices.length > 0) {
      setSaveError(notice(messages.cannotSaveInvalidPrices, { count: invalidPrices.length }));
      return;
    }

    setIsSaving(true);
    setSaveSuccess(false);
    setSaveError(null);

    try {
      const success = await updatePricing(formValues);

      if (success) {
        setSaveSuccess(true);
        setTimeout(() => setSaveSuccess(false), 3000);
      } else {
        setSaveError(notice(messages.saveFailed));
      }
    } catch (err) {
      console.error('Save error:', err);
      setSaveError(noticeFor(messages.errorDetail, err));
    } finally {
      setIsSaving(false);
    }
  };

  const handleRestoreAllDefaults = async () => {
    setIsRestoring(true);
    setSaveSuccess(false);
    setSaveError(null);

    try {
      const success = await restoreDefaultPricing();

      if (success) {
        setSaveSuccess(true);
        setShowRestoreModal(false);
        setTimeout(() => setSaveSuccess(false), 3000);
      } else {
        setSaveError(notice(messages.restoreFailed));
      }
    } catch (err) {
      console.error('Restore error:', err);
      setSaveError(noticeFor(messages.errorDetail, err));
    } finally {
      setIsRestoring(false);
    }
  };

  const handleAddService = () => {
    if (!newServiceName.trim() || newServiceUnits.length === 0) {
      return;
    }

    const newFormValues = JSON.parse(JSON.stringify(formValues));
    if (!newFormValues.pricing) {
      newFormValues.pricing = [];
    }

    // Build units array from dynamic entries
    const units = newServiceUnits
      .filter((unit) => unit.name.trim() && unit.price.trim())
      .map((unit) => ({
        name: unit.name.trim(),
        price: unit.price.trim(),
      }));

    if (units.length > 0) {
      newFormValues.pricing.push({
        name: newServiceName.trim(),
        units,
      });

      setFormValues(newFormValues);
      setJsonContent(JSON.stringify(newFormValues, null, 2));
      try {
        setYamlContent(yaml.dump(newFormValues));
      } catch (e) {
        console.error('Error converting to YAML:', e);
      }
    }

    // Reset modal state
    setShowAddServiceModal(false);
    setNewServiceName('');
    setNewServiceUnits([{ name: '', price: '' }]);
  };

  // A price typed into the Add Service modal. Left empty, the row is dropped on
  // Add rather than saved, so only a non-empty value can be invalid; it is
  // trimmed on Add, so it is judged trimmed.
  const newUnitPriceInvalid = (price: string): boolean => price.trim() !== '' && parsePrice(price.trim()) === null;

  // Helper functions for managing dynamic units in Add Service modal
  const handleAddUnit = () => {
    setNewServiceUnits([...newServiceUnits, { name: '', price: '' }]);
  };

  const handleRemoveUnit = (index: number): void => {
    if (newServiceUnits.length > 1) {
      setNewServiceUnits(newServiceUnits.filter((_, i) => i !== index));
    }
  };

  const handleUpdateUnit = (index: number, field: 'name' | 'price', value: string): void => {
    const updated = [...newServiceUnits];
    updated[index][field] = value;
    setNewServiceUnits(updated);
  };

  const handleExport = () => {
    try {
      let content;
      let mimeType;
      let fileExtension;

      if (exportFormat === 'yaml') {
        content = yaml.dump(formValues);
        mimeType = 'text/yaml';
        fileExtension = 'yaml';
      } else {
        content = JSON.stringify(formValues, null, 2);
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
      setSaveError(noticeFor(messages.exportFailed, err));
    }
  };

  const handleImport = (event: React.ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (e: ProgressEvent<FileReader>) => {
      try {
        setImportError(null);
        const content = e.target?.result as string;

        const importedPricing = file.name.endsWith('.yaml') || file.name.endsWith('.yml') ? yaml.load(content) : JSON.parse(content);

        if (importedPricing && typeof importedPricing === 'object') {
          setFormValues(importedPricing);
          setJsonContent(JSON.stringify(importedPricing, null, 2));
          try {
            setYamlContent(yaml.dump(importedPricing));
          } catch (yamlErr) {
            console.error('Error converting to YAML:', yamlErr);
          }
          setSaveSuccess(false);
          setSaveError(null);
        } else {
          setImportError(notice(messages.invalidFileFormat));
        }
      } catch (err) {
        setImportError(noticeFor(messages.importFailed, err, !(file.name.endsWith('.yaml') || file.name.endsWith('.yml'))));
      }
    };
    reader.readAsText(file);
    event.target.value = '';
  };

  // Update a specific unit price
  const updateUnitPrice = (apiName: string, unitName: string, newPrice: string): void => {
    const newFormValues = JSON.parse(JSON.stringify(formValues));
    const entry = newFormValues.pricing.find((e: PricingEntry) => e.name === apiName);
    if (entry && entry.units) {
      const unit = entry.units.find((u: PricingUnit) => u.name === unitName);
      if (unit) {
        unit.price = newPrice;
        setFormValues(newFormValues);
        setJsonContent(JSON.stringify(newFormValues, null, 2));
        try {
          setYamlContent(yaml.dump(newFormValues));
        } catch (e) {
          console.error('Error converting to YAML:', e);
        }
      }
    }
  };

  // Delete a specific unit
  const handleDeleteUnit = (apiName: string, unitName: string): void => {
    const newFormValues = JSON.parse(JSON.stringify(formValues));
    const entry = newFormValues.pricing.find((e: PricingEntry) => e.name === apiName);
    if (entry && entry.units) {
      entry.units = entry.units.filter((u: PricingUnit) => u.name !== unitName);
      // Remove entry if no units remain
      if (entry.units.length === 0) {
        newFormValues.pricing = newFormValues.pricing.filter((e: PricingEntry) => e.name !== apiName);
      }
      setFormValues(newFormValues);
      setJsonContent(JSON.stringify(newFormValues, null, 2));
      try {
        setYamlContent(yaml.dump(newFormValues));
      } catch (e) {
        console.error('Error converting to YAML:', e);
      }
    }
  };

  // Render pricing table for a service
  const renderServiceTable = (serviceEntries: PricingEntry[]): React.JSX.Element | null => {
    if (!serviceEntries || serviceEntries.length === 0) {
      return <Box color="text-status-inactive">{intl.formatMessage(messages.noDataHeader)}</Box>;
    }

    // Flatten entries into rows: API name + each unit as a row
    const items: PricingTableItem[] = [];
    serviceEntries.forEach((entry) => {
      if (entry.units && Array.isArray(entry.units)) {
        entry.units.forEach((unit) => {
          items.push({
            apiName: entry.name,
            displayName: entry.name.includes('/') ? entry.name.split('/').slice(1).join('/') : entry.name,
            unitName: unit.name,
            price: unit.price,
          });
        });
      }
    });

    if (items.length === 0) return null;

    return (
      <Table
        columnDefinitions={[
          {
            id: 'api',
            header: intl.formatMessage(messages.colService),
            cell: (item) => <span>{item.displayName}</span>,
            width: 400,
          },
          {
            id: 'unit',
            header: intl.formatMessage(messages.colUnit),
            cell: (item) => <span>{unitLabel(intl, item.unitName)}</span>,
            width: 180,
          },
          {
            id: 'price',
            header: intl.formatMessage(messages.colPrice),
            cell: (item) => {
              const invalid = parsePrice(item.price) === null;
              return (
                <FormField errorText={invalid ? intl.formatMessage(messages.invalidPrice) : undefined}>
                  <Input
                    type="text"
                    value={String(item.price)}
                    invalid={invalid}
                    onChange={({ detail }) => updateUnitPrice(item.apiName, item.unitName, detail.value)}
                    disabled={!isAdmin}
                    readOnly={!isAdmin}
                  />
                </FormField>
              );
            },
            width: 200,
          },
          {
            id: 'actions',
            header: intl.formatMessage(messages.colActions),
            cell: (item) => {
              const defaultPrice = defaultPriceOf(item.apiName, item.unitName);
              if (defaultPrice === undefined) {
                return (
                  <SpaceBetween direction="horizontal" size="xs">
                    <Button
                      variant="icon"
                      iconName="remove"
                      onClick={() => handleDeleteUnit(item.apiName, item.unitName)}
                      disabled={!isAdmin}
                      ariaLabel={intl.formatMessage(messages.deleteUnit)}
                    />
                  </SpaceBetween>
                );
              }
              // A default unit: saved prices are laid over the defaults per unit,
              // so deleting one would only last until the next save and reload.
              // It can be overridden, and restored to its default price.
              const atDefault = !pricesDiffer(String(item.price ?? ''), defaultPrice);
              return (
                <SpaceBetween direction="horizontal" size="xs">
                  <Button
                    variant="icon"
                    iconName="undo"
                    onClick={() => updateUnitPrice(item.apiName, item.unitName, defaultPrice)}
                    disabled={!isAdmin || atDefault}
                    disabledReason={isAdmin && atDefault ? intl.formatMessage(messages.restoreDefaultPriceDisabledReason) : undefined}
                    ariaLabel={intl.formatMessage(messages.restoreDefaultPrice)}
                  />
                  <Button
                    variant="icon"
                    iconName="remove"
                    disabled
                    disabledReason={isAdmin ? intl.formatMessage(messages.deleteDefaultUnitDisabledReason) : undefined}
                    ariaLabel={intl.formatMessage(messages.deleteUnit)}
                  />
                </SpaceBetween>
              );
            },
            width: 100,
          },
        ]}
        items={items}
        variant="embedded"
        stripedRows
        sortingDisabled
      />
    );
  };

  // Render a service section
  const renderServiceSection = (service: string, serviceEntries: PricingEntry[]): React.JSX.Element => {
    return (
      <ExpandableSection
        headerText={intl.formatMessage(messages.sectionHeader, { service: getServiceDisplayName(service) })}
        defaultExpanded={false}
        key={service}
      >
        <Box padding="s">{renderServiceTable(serviceEntries)}</Box>
      </ExpandableSection>
    );
  };

  if (loading) {
    return (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.title)}</Header>}>
        <Box textAlign="center" padding="l">
          <Spinner size="large" />
          <Box padding="s">{intl.formatMessage(messages.loading)}</Box>
        </Box>
      </Container>
    );
  }

  if (error) {
    return (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.title)}</Header>}>
        <Alert type="error" header={intl.formatMessage(messages.loadErrorHeader)}>
          <SpaceBetween size="s">
            <div>{error}</div>
            <Box>
              <Button {...({ onClick: fetchPricing } as Record<string, unknown>)} variant="primary">
                {intl.formatMessage(messages.retry)}
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  if (!pricing) {
    return (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.title)}</Header>}>
        <Alert type="error" header={intl.formatMessage(messages.unavailableHeader)}>
          <SpaceBetween size="s">
            <div>{intl.formatMessage(messages.unavailableBody)}</div>
            <Box>
              <Button {...({ onClick: fetchPricing } as Record<string, unknown>)} variant="primary">
                {intl.formatMessage(messages.retry)}
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  const groupedPricing = groupPricingByService(formValues.pricing || []);
  const services = Object.keys(groupedPricing).sort((a, b) => {
    const orderA = Object.hasOwn(serviceDisplayOrder, a) ? serviceDisplayOrder[a] : 999;
    const orderB = Object.hasOwn(serviceDisplayOrder, b) ? serviceDisplayOrder[b] : 999;
    if (orderA !== orderB) {
      return orderA - orderB;
    }
    return new Intl.Collator(intl.locale).compare(a, b);
  });

  return (
    <>
      {/* Add Service/API Modal */}
      <Modal
        visible={showAddServiceModal}
        onDismiss={() => {
          setShowAddServiceModal(false);
          setNewServiceName('');
          setNewServiceUnits([{ name: '', price: '' }]);
        }}
        header={intl.formatMessage(messages.addModalHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="link"
                onClick={() => {
                  setShowAddServiceModal(false);
                  setNewServiceName('');
                  setNewServiceUnits([{ name: '', price: '' }]);
                }}
              >
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button
                variant="primary"
                onClick={handleAddService}
                disabled={
                  !newServiceName.trim() || newServiceUnits.length === 0 || newServiceUnits.some((u) => newUnitPriceInvalid(u.price))
                }
              >
                {intl.formatMessage(messages.add)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="l">
          <FormField
            label={intl.formatMessage(messages.serviceNameLabel)}
            description={intl.formatMessage(messages.serviceNameDescription)}
          >
            <Input
              value={newServiceName}
              onChange={({ detail }) => setNewServiceName(detail.value)}
              placeholder={intl.formatMessage(messages.serviceNamePlaceholder)}
            />
          </FormField>

          <FormField label={intl.formatMessage(messages.unitsLabel)} description={intl.formatMessage(messages.unitsDescription)}>
            <SpaceBetween direction="vertical" size="s">
              {newServiceUnits.map((unit, index) => (
                // eslint-disable-next-line react/no-array-index-key
                <SpaceBetween key={index} direction="horizontal" size="xs">
                  {/* 302 px wide: the French placeholder, « Nom de l’unité (p. ex. pages, inputTokens) », is
                      272 px wide and the English one 237, and the field's own width gave them 177, so
                      both were cut. 272 + 26 (the field's padding and border) = 298, plus 4 px to
                      spare; the row still fits the dialog with the price field and its button. */}
                  <div style={{ width: 302 }}>
                    <Input
                      value={unit.name}
                      onChange={({ detail }) => handleUpdateUnit(index, 'name', detail.value)}
                      placeholder={intl.formatMessage(messages.unitNamePlaceholder)}
                      ariaLabel={intl.formatMessage(messages.unitNameAria)}
                    />
                  </div>
                  <FormField errorText={newUnitPriceInvalid(unit.price) ? intl.formatMessage(messages.invalidPrice) : undefined}>
                    <Input
                      type="text"
                      value={unit.price}
                      invalid={newUnitPriceInvalid(unit.price)}
                      onChange={({ detail }) => handleUpdateUnit(index, 'price', detail.value)}
                      placeholder={intl.formatMessage(messages.unitPricePlaceholder)}
                      ariaLabel={intl.formatMessage(messages.unitPriceAria)}
                    />
                  </FormField>
                  <Button
                    variant="icon"
                    iconName="remove"
                    onClick={() => handleRemoveUnit(index)}
                    disabled={newServiceUnits.length <= 1}
                    ariaLabel={intl.formatMessage(messages.removeUnit)}
                  />
                </SpaceBetween>
              ))}
              <Button variant="normal" iconName="add-plus" onClick={handleAddUnit}>
                {intl.formatMessage(messages.addUnit)}
              </Button>
            </SpaceBetween>
          </FormField>
        </SpaceBetween>
      </Modal>

      {/* Restore All Defaults Confirmation Modal */}
      <Modal
        visible={showRestoreModal}
        onDismiss={() => setShowRestoreModal(false)}
        header={intl.formatMessage(messages.restoreModalHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowRestoreModal(false)}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" onClick={handleRestoreAllDefaults} loading={isRestoring}>
                {intl.formatMessage(messages.restoreConfirm)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Box variant="span">{intl.formatMessage(messages.restoreBody)}</Box>
      </Modal>

      <Modal
        visible={showExportModal}
        onDismiss={() => setShowExportModal(false)}
        header={intl.formatMessage(messages.exportModalHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowExportModal(false)}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" onClick={handleExport}>
                {intl.formatMessage(messages.exportConfirm)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="l">
          <FormField label={intl.formatMessage(messages.fileFormat)}>
            <RadioGroup
              value={exportFormat}
              onChange={({ detail }) => setExportFormat(detail.value)}
              items={[
                { value: 'json', label: 'JSON' },
                { value: 'yaml', label: 'YAML' },
              ]}
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.fileName)}>
            <Input value={exportFileName} onChange={({ detail }) => setExportFileName(detail.value)} placeholder="pricing" />
          </FormField>
        </SpaceBetween>
      </Modal>

      <Container
        header={
          <Header
            variant="h2"
            description={
              <FormattedMessage
                {...messages.pageDescription}
                values={{
                  strong: (chunks) => <strong>{chunks}</strong>,
                  bedrockLink: (chunks) => (
                    <a href="https://aws.amazon.com/bedrock/pricing/" target="_blank" rel="noopener noreferrer">
                      {chunks}
                    </a>
                  ),
                  textractLink: (chunks) => (
                    <a href="https://aws.amazon.com/textract/pricing/" target="_blank" rel="noopener noreferrer">
                      {chunks}
                    </a>
                  ),
                }}
              />
            }
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <ViewModeDropdown value={viewMode} modes={VIEW_MODES} onChange={setViewMode} />
                <Button variant="normal" onClick={() => setShowExportModal(true)}>
                  {intl.formatMessage(messages.export)}
                </Button>
                {isAdmin && (
                  <>
                    <Button variant="normal" onClick={() => document.getElementById('import-pricing-file')?.click()}>
                      {intl.formatMessage(messages.import)}
                    </Button>
                    <input
                      id="import-pricing-file"
                      type="file"
                      accept=".json,.yaml,.yml"
                      style={{ display: 'none' }}
                      onChange={handleImport}
                    />
                    <Button variant="normal" onClick={() => setShowAddServiceModal(true)}>
                      {intl.formatMessage(messages.addService)}
                    </Button>
                    <Button variant="normal" onClick={() => setShowRestoreModal(true)} disabled={!hasCustomizations()}>
                      {intl.formatMessage(messages.restoreAll)}
                    </Button>
                    <Button variant="primary" onClick={handleSave} loading={isSaving}>
                      {intl.formatMessage(messages.save)}
                    </Button>
                  </>
                )}
              </SpaceBetween>
            }
          >
            {isAdmin ? intl.formatMessage(messages.headingAdmin) : intl.formatMessage(messages.headingViewer)}
          </Header>
        }
      >
        <Form>
          {refreshing && (
            <Alert type="info" header={intl.formatMessage(messages.syncingHeader)}>
              <Box {...({ display: 'flex', alignItems: 'center' } as Record<string, unknown>)}>
                <Spinner {...({ size: 'normal' } as Record<string, unknown>)} />
                <Box margin={{ left: 's' }}>{intl.formatMessage(messages.syncingBody)}</Box>
              </Box>
            </Alert>
          )}

          {saveSuccess && (
            <Alert type="success" dismissible onDismiss={() => setSaveSuccess(false)} header={intl.formatMessage(messages.savedHeader)}>
              {intl.formatMessage(messages.savedBody)}
            </Alert>
          )}

          {saveError && (
            <Alert type="error" dismissible onDismiss={() => setSaveError(null)} header={intl.formatMessage(messages.saveErrorHeader)}>
              {showNotice(saveError)}
            </Alert>
          )}

          {importError && (
            <Alert type="error" dismissible onDismiss={() => setImportError(null)} header={intl.formatMessage(messages.importErrorHeader)}>
              {showNotice(importError)}
            </Alert>
          )}

          {validationErrors.length > 0 && (
            <Alert type="warning" header={intl.formatMessage(messages.validationHeader)}>
              <ul>
                {validationErrors.map((e, index) => (
                  // eslint-disable-next-line react/no-array-index-key
                  <li key={index}>
                    {intl.formatMessage(e.format === 'json' ? messages.invalidJson : messages.invalidYaml, {
                      error: e.format === 'json' ? getJsonValidationError({ message: e.detail, toString: () => e.detail }, intl) : e.detail,
                    })}
                  </li>
                ))}
              </ul>
            </Alert>
          )}

          {invalidPrices.length > 0 && (
            <Alert type="warning" header={intl.formatMessage(messages.invalidPricesHeader)}>
              <ul>
                {invalidPrices.map((p, index) => (
                  // eslint-disable-next-line react/no-array-index-key
                  <li key={index}>
                    {intl.formatMessage(messages.invalidPriceItem, {
                      apiName: p.apiName,
                      unitName: unitLabel(intl, p.unitName),
                      price: String(p.price ?? ''),
                    })}
                  </li>
                ))}
              </ul>
            </Alert>
          )}

          <Box padding="s">
            {viewMode === 'form' && (
              <SpaceBetween size="l">
                {isAdmin && <Box color="text-body-secondary">{intl.formatMessage(messages.defaultUnitsAlwaysApply)}</Box>}
                {services.length === 0 ? (
                  <Alert type="info" header={intl.formatMessage(messages.noDataHeader)}>
                    <SpaceBetween size="s">
                      <Box>{intl.formatMessage(messages.noDataBody)}</Box>
                    </SpaceBetween>
                  </Alert>
                ) : (
                  services.map((service) => renderServiceSection(service, groupedPricing[service]))
                )}
              </SpaceBetween>
            )}

            {viewMode === 'json' && (
              <Editor
                height="70vh"
                defaultLanguage="json"
                value={jsonContent}
                onChange={isAdmin ? handleJsonEditorChange : undefined}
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
                  readOnly: !isAdmin,
                }}
              />
            )}

            {viewMode === 'yaml' && (
              <Box>
                <Editor
                  height="70vh"
                  defaultLanguage="yaml"
                  value={yamlContent === YAML_CONVERT_FAILED ? intl.formatMessage(messages.yamlConvertFailed) : yamlContent}
                  onChange={isAdmin ? handleYamlEditorChange : undefined}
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
                    readOnly: !isAdmin,
                  }}
                />
              </Box>
            )}
          </Box>
        </Form>
      </Container>
    </>
  );
};

export default PricingLayout;
