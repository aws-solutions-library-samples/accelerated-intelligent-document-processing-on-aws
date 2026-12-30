// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable react/no-array-index-key */

import React, { useEffect, useState, useMemo } from 'react';
import {
  Box,
  SpaceBetween,
  FormField,
  Input,
  Textarea,
  Toggle,
  Select,
  Button,
  Header,
  Container,
  ExpandableSection,
  Modal,
  Tabs,
  Alert,
} from '@cloudscape-design/components';
import type { BoxProps } from '@cloudscape-design/components';
import { useNavigate } from 'react-router';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import SchemaBuilder from '../json-schema-builder/SchemaBuilder';
import type { PolicyRuleFindings } from '../json-schema-builder/utils/specificity';
import FieldDescription, { stripInlineMarkdown } from './FieldDescription';
import { humanizeKey } from './config-schema-text';
import { localizeConfigSchema } from './localize-config-schema';
import RoutingLayout from '../config-routing/RoutingLayout';
import { AddHookMenu, AddRoutingTableModal, HookRunOrder, RoutingTableHookRow } from '../config-routing/RoutingTableHooks';
import { hookStageOfPath } from '../config-routing/routing-stages';
import { hookListOrder, placeTable, unplaceTable } from '../config-routing/routing-tables';
import WorkflowTab from '../config-workflow/WorkflowTab';
import type { WorkflowTarget } from '../config-workflow/workflow-graph';
import { readRouting, type RoutingConfig } from '../config-routing/routing-types';
import useSyntheticDataGenerator from '../../hooks/use-synthetic-data-generator';
import useUserRole from '../../hooks/use-user-role';
import { TEST_STUDIO_PATH } from '../../routes/constants';
import { blueprintService, blueprintServiceName, isBlueprintModeFlagPath, usesAwsBlueprints } from '../../utils/blueprint-mode';
import {
  HOOK_ONLY_POLICY,
  hookOnlyFieldRule,
  isHookOnlyProfile,
  isRejectedValue,
  type HookOnlyFieldRule,
} from '../../utils/hook-only-policy';
import { HookOnlyProfileContext } from '../../contexts/hook-only-profile';
import { hookOnlyFieldMessages, hookOnlyOptionMessage, hookOnlySettingMessage } from '../common/hook-only-messages';

const messages = defineMessages<{
  routingTab: NoMessageValues;
  workflowTab: NoMessageValues;
  generateWritersOnly: NoMessageValues;
  adminOnlySection: NoMessageValues;
  adminOnlyField: NoMessageValues;
  blueprintModeOn: { readonly service: string };
  blueprintModeOff: NoMessageValues;
  generateTestSet: NoMessageValues;
  constraintMin: { readonly value: string };
  constraintMax: { readonly value: string };
  nameRequired: NoMessageValues;
  nameExists: NoMessageValues;
  collapseSection: NoMessageValues;
  expandSection: NoMessageValues;
  collapseList: NoMessageValues;
  expandList: NoMessageValues;
  listHeading: { readonly label: string; readonly count: number };
  customized: NoMessageValues;
  noItems: NoMessageValues;
  removeItem: NoMessageValues;
  itemNumbered: { readonly label: string; readonly number: number };
  addItem: { readonly label: string };
  expandEditor: NoMessageValues;
  restoreDefault: NoMessageValues;
  unsavedChange: NoMessageValues;
  processingSettingsTab: NoMessageValues;
  profileDescriptionLabel: NoMessageValues;
  profileDescriptionHint: NoMessageValues;
  profileDescriptionTooLong: NoMessageValues;
  profileDescriptionPlaceholder: NoMessageValues;
  documentSchemaTab: NoMessageValues;
  policySchemaTab: NoMessageValues;
  addNewItemHeader: { readonly label: string };
  addItemHeader: NoMessageValues;
  cancel: NoMessageValues;
  add: NoMessageValues;
  nameLabel: NoMessageValues;
  nameHint: NoMessageValues;
  namePlaceholder: NoMessageValues;
  editFieldHeader: { readonly label: string };
  editHeader: NoMessageValues;
  done: NoMessageValues;
}>({
  blueprintModeOn: {
    id: 'configuration.builder.blueprintModeOn',
    defaultMessage:
      'Switching to Blueprint mode replaces the OCR / Classification / Extraction steps with {service}. Those sections are hidden and the Blueprint mode settings apply instead. Save to keep this change.',
    description:
      'Warning under the Blueprint mode toggle of the configuration form after it was turned on and not yet saved. {service} is the AWS service the profile selects: Amazon Bedrock Data Automation or Amazon Textract Insights.',
  },
  blueprintModeOff: {
    id: 'configuration.builder.blueprintModeOff',
    defaultMessage:
      'Switching off Blueprint mode restores the OCR / Classification / Extraction pipeline and hides the Blueprint mode settings. Save to keep this change.',
    description: 'Warning under the Blueprint mode toggle of the configuration form after it was turned off and not yet saved.',
  },
  routingTab: {
    id: 'configuration.builder.routingTab',
    defaultMessage: 'Routing Rules',
    description: 'Label of the configuration tab that holds the routing rules of a profile.',
  },
  workflowTab: {
    id: 'configuration.builder.workflowTab',
    defaultMessage: 'Workflow',
    description: 'Label of the configuration tab that draws what happens to a document under the profile.',
  },
  adminOnlySection: {
    id: 'configuration.builder.adminOnlySection',
    defaultMessage:
      'Only Admins can change these settings, because they control what the pipeline runs and how documents are checked and reviewed.',
    description:
      'Notice above a group of configuration settings shown read-only to a user who is not an Admin (for example the human review, malware scanning or pre-processing hook settings).',
  },
  adminOnlyField: {
    id: 'configuration.builder.adminOnlyField',
    defaultMessage: 'Only Admins can change this setting, because it names what the pipeline runs.',
    description:
      'Note under one configuration setting shown read-only to a user who is not an Admin, such as a LambdaHook function ARN or a list of post-step hooks.',
  },
  generateWritersOnly: {
    id: 'configuration.builder.generateWritersOnly',
    defaultMessage: 'Generating a test set is available to Admins and Authors.',
    description:
      'Reason shown on the disabled Generate test set button of the Document Schema tab, for a user who is not an Admin or Author.',
  },
  generateTestSet: {
    id: 'configuration.builder.generateTestSet',
    defaultMessage: 'Generate test set',
    description:
      'Button on the Document Schema tab of the configuration page that opens Test Studio to generate a test set for this profile.',
  },
  constraintMin: {
    id: 'configuration.builder.constraintMin',
    defaultMessage: 'Min: {value}',
    description: 'Constraint shown under a number setting of the configuration editor. {value} is the smallest value allowed.',
  },
  constraintMax: {
    id: 'configuration.builder.constraintMax',
    defaultMessage: 'Max: {value}',
    description: 'Constraint shown under a number setting of the configuration editor. {value} is the largest value allowed.',
  },
  nameRequired: {
    id: 'configuration.builder.nameRequired',
    defaultMessage: 'Name is required',
    description: 'Error in the dialog that adds an entry to a list of the configuration editor, when no name was entered.',
  },
  nameExists: {
    id: 'configuration.builder.nameExists',
    defaultMessage: 'An item with this name already exists',
    description:
      'Error in the dialog that adds an entry to a list of the configuration editor, when the list already has an entry of that name.',
  },
  collapseSection: {
    id: 'configuration.builder.collapseSection',
    defaultMessage: 'Collapse section',
    description: 'Accessible name of the button that collapses a section of the configuration editor.',
  },
  expandSection: {
    id: 'configuration.builder.expandSection',
    defaultMessage: 'Expand section',
    description: 'Accessible name of the button that expands a section of the configuration editor.',
  },
  collapseList: {
    id: 'configuration.builder.collapseList',
    defaultMessage: 'Collapse list',
    description: 'Accessible name of the button that collapses a list of entries in the configuration editor.',
  },
  expandList: {
    id: 'configuration.builder.expandList',
    defaultMessage: 'Expand list',
    description: 'Accessible name of the button that expands a list of entries in the configuration editor.',
  },
  listHeading: {
    id: 'configuration.builder.listHeading',
    defaultMessage: '{label} ({count})',
    description:
      "Heading of a list of entries in the configuration editor. {label} is the list's name, such as Classes, and {count} the number of entries in it.",
  },
  customized: {
    id: 'configuration.builder.customized',
    defaultMessage: '(customized)',
    description: 'Marker after a list or list entry of the configuration editor whose value differs from the default configuration.',
  },
  noItems: {
    id: 'configuration.builder.noItems',
    defaultMessage: 'No items added yet',
    description: 'Shown in an empty list of the configuration editor.',
  },
  removeItem: {
    id: 'configuration.builder.removeItem',
    defaultMessage: 'Remove item',
    description: 'Accessible name of the button that removes an entry from a list of the configuration editor.',
  },
  itemNumbered: {
    id: 'configuration.builder.itemNumbered',
    defaultMessage: '{label} {number}',
    description:
      'Name shown for an unnamed entry of a list in the configuration editor. {label} is the name of one entry, such as Class, and {number} its position in the list.',
  },
  addItem: {
    id: 'configuration.builder.addItem',
    defaultMessage: 'Add {label}',
    description: 'Button under a list of the configuration editor that adds an entry. {label} is the name of one entry, such as Class.',
  },
  expandEditor: {
    id: 'configuration.builder.expandEditor',
    defaultMessage: 'Expand editor',
    description: 'Link under a prompt setting of the configuration editor that opens a larger editor for it.',
  },
  restoreDefault: {
    id: 'configuration.builder.restoreDefault',
    defaultMessage: 'Restore default',
    description: 'Link beside a setting of the configuration editor whose value differs from the default; it puts the default value back.',
  },
  unsavedChange: {
    id: 'configuration.builder.unsavedChange',
    defaultMessage: 'Unsaved change',
    description: 'Tooltip of the dot beside a setting of the configuration editor that was changed and not yet saved.',
  },
  processingSettingsTab: {
    id: 'configuration.builder.processingSettingsTab',
    defaultMessage: 'Processing Settings',
    description: 'Label of the configuration page tab that holds the processing settings of a profile.',
  },
  profileDescriptionLabel: {
    id: 'configuration.builder.profileDescriptionLabel',
    defaultMessage: 'Profile Description',
    description:
      'Label of the field, at the top of the Processing Settings tab, that holds a short description of the configuration profile.',
  },
  profileDescriptionHint: {
    id: 'configuration.builder.profileDescriptionHint',
    defaultMessage: 'Optional description for this configuration profile (max 200 characters)',
    description: 'Help text of the Profile Description field of the configuration page.',
  },
  profileDescriptionTooLong: {
    id: 'configuration.builder.profileDescriptionTooLong',
    defaultMessage: 'Description cannot exceed 200 characters',
    description: 'Error under the Profile Description field of the configuration page when the description is too long.',
  },
  profileDescriptionPlaceholder: {
    id: 'configuration.builder.profileDescriptionPlaceholder',
    defaultMessage: 'Enter a description for this configuration profile...',
    description: 'Placeholder of the Profile Description field of the configuration page.',
  },
  documentSchemaTab: {
    id: 'configuration.builder.documentSchemaTab',
    defaultMessage: 'Document Schema',
    description: "Label of the configuration page tab that edits the profile's document classes.",
  },
  policySchemaTab: {
    id: 'configuration.builder.policySchemaTab',
    defaultMessage: 'Policy Schema',
    description: "Label of the configuration page tab that edits the profile's policy classes (rule validation).",
  },
  addNewItemHeader: {
    id: 'configuration.builder.addNewItemHeader',
    defaultMessage: 'Add new {label}',
    description:
      'Heading of the dialog that adds an entry to a list of the configuration editor. {label} is the name of one entry, such as Class.',
  },
  addItemHeader: {
    id: 'configuration.builder.addItemHeader',
    defaultMessage: 'Add Item',
    description: 'Heading of the dialog that adds an entry to a list of the configuration editor, when the list names no entry type.',
  },
  cancel: {
    id: 'configuration.builder.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the dialog that adds an entry to a list of the configuration editor, adding nothing.',
  },
  add: {
    id: 'configuration.builder.add',
    defaultMessage: 'Add',
    description: 'Button that adds the entry in the dialog that adds an entry to a list of the configuration editor.',
  },
  nameLabel: {
    id: 'configuration.builder.nameLabel',
    defaultMessage: 'Name',
    description: 'Label of the name field in the dialog that adds an entry to a list of the configuration editor.',
  },
  nameHint: {
    id: 'configuration.builder.nameHint',
    defaultMessage: 'Enter a unique name for this item',
    description: 'Help text of the name field in the dialog that adds an entry to a list of the configuration editor.',
  },
  namePlaceholder: {
    id: 'configuration.builder.namePlaceholder',
    defaultMessage: 'Enter name',
    description: 'Placeholder of the name field in the dialog that adds an entry to a list of the configuration editor.',
  },
  editFieldHeader: {
    id: 'configuration.builder.editFieldHeader',
    defaultMessage: 'Edit {label}',
    description: "Heading of the large editor for a prompt setting of the configuration editor. {label} is the setting's label.",
  },
  editHeader: {
    id: 'configuration.builder.editHeader',
    defaultMessage: 'Edit',
    description: 'Heading of the large editor for a prompt setting of the configuration editor, before it names a setting.',
  },
  done: {
    id: 'configuration.builder.done',
    defaultMessage: 'Done',
    description: 'Button that closes the large editor for a prompt setting of the configuration editor.',
  },
});

// A setting only an Admin may change, shown read-only to anyone else, with a note. The
// API marks these in the schema (`adminOnly`) from the same definition its write guard
// refuses an Author's change to them with (idp_common.config.admin_settings); the
// controls inside are rendered read-only by renderField.
const AdminOnlySetting = ({ group, children }: { group: boolean; children: React.ReactNode }): React.JSX.Element => (
  <SpaceBetween size="xxs">
    {group && (
      <Alert type="info">
        <FormattedMessage {...messages.adminOnlySection} />
      </Alert>
    )}
    <div data-admin-only="true">{children}</div>
    {!group && (
      <Box variant="small" color="text-body-secondary">
        <FormattedMessage {...messages.adminOnlyField} />
      </Box>
    )}
  </SpaceBetween>
);

const GenerateTestSetButton = ({ canWrite, onClick }: { canWrite: boolean; onClick: () => void }): React.JSX.Element => {
  const intl = useIntl();
  return (
    <Button iconName="add-plus" onClick={onClick} disabled={!canWrite} disabledReason={intl.formatMessage(messages.generateWritersOnly)}>
      <FormattedMessage {...messages.generateTestSet} />
    </Button>
  );
};

// Its own component so that `useIntl` runs only once the Blueprint-mode toggle has changed.
const BlueprintModeChangeWarning = ({
  turnedOn,
  formValues,
}: {
  turnedOn: boolean;
  formValues: Record<string, unknown>;
}): React.JSX.Element => {
  const intl = useIntl();
  return turnedOn ? (
    <FormattedMessage {...messages.blueprintModeOn} values={{ service: blueprintServiceName(blueprintService(formValues), intl) }} />
  ) : (
    <FormattedMessage {...messages.blueprintModeOff} />
  );
};

/**
 * What a field says in a hook-only profile (see utils/hook-only-policy.ts): the
 * constraint under it, and a warning when its current value is one a save is refused
 * for. Built only while the edited profile is hook-only, so a form without the setting
 * renders exactly as before.
 */
const hookOnlyNotes = (
  rule: HookOnlyFieldRule,
  value: unknown,
  hasChoices: boolean,
): { constraint: React.ReactNode; warning?: React.ReactNode } => {
  if (rule.kind === 'refused_feature') {
    return { constraint: <FormattedMessage {...hookOnlySettingMessage(rule.feature)} /> };
  }
  if (rule.kind === 'rejected_option') {
    const reason = <FormattedMessage {...hookOnlyOptionMessage(rule.option)} />;
    return isRejectedValue(rule, value) ? { constraint: undefined, warning: reason } : { constraint: reason };
  }
  const named = value !== undefined && value !== null && String(value) !== '' ? String(value) : null;
  return {
    constraint: (
      <FormattedMessage
        {...(!hasChoices
          ? hookOnlyFieldMessages.enterLambdaHook
          : rule.emptyAllowed
            ? hookOnlyFieldMessages.lambdaHookOrEmpty
            : hookOnlyFieldMessages.lambdaHookOnly)}
      />
    ),
    warning:
      named && named !== HOOK_ONLY_POLICY.lambdaHookModel ? (
        <FormattedMessage {...hookOnlyFieldMessages.valueNotAllowed} values={{ value: named }} />
      ) : undefined,
  };
};

// Numeric sort weight for a schema property's `order`.
//
// Fractional orders are used deliberately to slot a new section between two
// existing ones without renumbering every sibling (e.g. `preprocessing: 2.5`
// before OCR, `postprocessing: 9.5` between Evaluation and Discovery). Those
// must NOT be truncated to an integer: parseInt('9.5') is 9, which ties with
// Evaluation and leaves the resulting position down to sort tie-breaking rather
// than the schema's stated intent. Non-numeric or absent values sort last.
const ORDER_LAST = 999;
function getOrderWeight(order: unknown): number {
  if (order === undefined || order === null) return ORDER_LAST;
  const parsed = parseFloat(String(order));
  return Number.isFinite(parsed) ? parsed : ORDER_LAST;
}

// Concise field label: prefer an explicit schema `title`, else humanize the key.
// The (potentially long) `description` is shown separately as help text.
function getFieldLabel(key: string, property: { title?: unknown }): string {
  const title = property?.title;
  return typeof title === 'string' && title.trim() ? title : humanizeKey(key);
}

// Whether a model ID exposes a reasoning-effort control. Mirrors the backend
// gate (idp_common/bedrock/client.py::is_claude_effort_model + is_grok_model +
// is_astra_model + the OpenAI Responses path): OpenAI GPT-5.x, OpenAI GPT-6
// Astra, xAI Grok, and Claude Sonnet 5 / Sonnet 4.6 / Opus 4.5-4.8 / Opus 5 /
// Opus 5.5 / Fable 5 (NOT Sonnet 4.5 or Haiku 4.5). Handles us./eu./global.
// prefixes, the :1m suffix, and dated/versioned foundation IDs via substring.
//
// The effort picklist is a superset across families and each backend drops the
// values its model rejects: Claude has no 'minimal', GPT-5.x has no
// 'xhigh'/'max', Grok accepts none/low/medium/high/xhigh but NOT 'max', and
// GPT-6 Astra accepts none/low/medium/high/xhigh/max but NOT 'minimal'.
const _CLAUDE_EFFORT_TOKENS = [
  'claude-sonnet-5',
  'claude-sonnet-4-6',
  'claude-opus-4-5',
  'claude-opus-4-6',
  'claude-opus-4-7',
  'claude-opus-4-8',
  'claude-opus-5',
  // Redundant by substring ('claude-opus-5' already matches 'claude-opus-5-5')
  // and listed anyway, so that a future Opus 5.x which does NOT take effort has to
  // be decided here rather than inheriting a match. On Opus 5.5 effort is the only
  // thinking control — thinking cannot be disabled — and its default is 'medium'
  // per the Bedrock model card (a default is not observable from a response),
  // not the 'high' every other model here defaults to.
  'claude-opus-5-5',
  // Redundant by substring in the same way ('claude-sonnet-5' already matches
  // 'claude-sonnet-5-5') and listed for the same reason. All five effort levels are
  // accepted (verified live on Converse, us.anthropic.claude-sonnet-5-5, us-east-1,
  // 2026-10-14). Its card default is 'high' — the ordinary one, NOT the 'medium'
  // that Opus 5.5 and Haiku 5.5 carry. Unlike Opus 5.5 thinking can be turned off,
  // but not with { type: 'disabled' }: this model wants { type: 'between_tools' }.
  'claude-sonnet-5-5',
  'claude-fable-5',
  // Haiku 5.5 is the first Haiku to accept effort — Haiku 4.5 rejects it with a
  // 400, which is why the comment above excludes it by name. Default 'medium' per
  // the model card, and unlike Opus 5.5 thinking can still be disabled here.
  'claude-haiku-5-5',
  // Sonnet 5.6 and Opus 5.6, redundant by substring and listed for the same reason
  // as the 5.5 entries. All five levels accepted (verified live on Converse, us.
  // profiles, us-east-1, 2026-12-21); card default 'medium'. Thinking cannot be
  // disabled on either, so effort is their only thinking control.
  'claude-sonnet-5-6',
  'claude-opus-5-6',
];
function modelSupportsReasoningEffort(modelId: unknown): boolean {
  if (typeof modelId !== 'string' || !modelId) {
    return false;
  }
  const id = modelId.toLowerCase();
  if (id.includes('openai.gpt-5') || id.includes('openai.gpt-6-astra') || id.includes('xai.grok')) {
    return true;
  }
  return _CLAUDE_EFFORT_TOKENS.some((t) => id.includes(t));
}

// Type for schema property definitions used throughout the config builder
interface SchemaProperty {
  type?: string;
  title?: string;
  properties?: Record<string, SchemaProperty>;
  items?: SchemaProperty;
  enum?: string[];
  default?: unknown;
  order?: string | number;
  description?: string;
  dependsOn?: {
    field: string;
    values?: unknown[];
    value?: unknown;
    valuePrefix?: string;
    // Show only when the dependency field holds a model ID that supports a
    // reasoning-effort control (OpenAI GPT-5.x or effort-capable Claude). Used
    // by the reasoning_effort selector, which applies to more than one model
    // family and therefore can't be gated by a single valuePrefix.
    reasoningCapable?: boolean;
  };
  // Show this field only when EVERY listed condition holds. Composes with
  // dependsOn and hideWhen (all three must pass to render).
  //
  // Why this exists alongside dependsOn: dependsOn takes exactly ONE field and
  // one value set, which cannot express "images are on AND granularity is
  // page" — the shape the classification panel needs, where granularity and
  // modality are deliberately independent settings whose combinations decide
  // what applies. Rather than growing dependsOn into something that means two
  // things depending on its keys, this is the n-condition form, and `not` gives
  // it the negation dependsOn also lacks.
  //
  // `field` resolves in the NEAREST ENCLOSING SCOPE that has it: from
  // `classification.combined.llm.image.target_width`, the field
  // `modality.images` is looked for at `...llm.image.modality.images`, then
  // `classification.combined.llm.modality.images`, and so on up to
  // `modality.images`. That is what lets
  // a condition reference a sibling object's field without spelling out the
  // whole path, which dependsOn (sibling-then-root only) cannot do.
  showWhen?: Array<{
    field: string;
    value?: unknown;
    values?: unknown[];
    not?: unknown;
    notValues?: unknown[];
  }>;
  // An authored group: renders a titled (optionally collapsible) section, and
  // renders even when its own key is absent from the stored configuration. See
  // the note in renderField — that second half is a property of every authored
  // group, not an opt-in, because a group whose key has never been written (or
  // was deleted when its last field was cleared) would otherwise be invisible
  // with every field inside it unreachable and nothing saying why. Modality,
  // whose two flags both default to empty, is permanently in that state.
  sectionLabel?: string;
  // Display text for enum values, keyed by the stored value. The stored value
  // never changes; only what the dropdown shows does (e.g. `combined` reads
  // "Split and classify together (one call)"). A value with no entry shows as
  // itself.
  enumLabels?: Record<string, string>;
  // Only Admins may change this setting: other users see it, and everything inside
  // it, read-only. Set by the API on the schema it serves, never in the template.
  adminOnly?: boolean | string;
  // For nested sectionLabel objects: auto-expand the collapsible section when a
  // sibling field matches (e.g. expand "Agentic Extraction" when enabled=true).
  expandWhen?: { field: string; value?: unknown };
  // Hide this field when an ABSOLUTE-path (form-root) field equals a value.
  // Composes with dependsOn; resolves cross-section (e.g. hide unused confidence
  // inference fields when extraction.confidence.mode === "integrated").
  hideWhen?: { field: string; value?: unknown };
  defaultExpanded?: boolean | string;
  // Nested sectionLabel object rendering: `collapsible: false` renders an
  // always-open group (bold header, no expand control) so its master toggle is
  // never hidden. `ghostGroup: true` renders children at the PARENT config path
  // (purely visual grouping — e.g. "Model parameters"/"Prompts" — no path change).
  collapsible?: boolean | string;
  ghostGroup?: boolean | string;
  nestLevel?: number;
  columns?: string | number;
  listLabel?: string;
  itemLabel?: string;
  minimum?: number;
  maximum?: number;
  format?: string;
  [key: string]: unknown;
}

// Extended Box props that allow style, className, event handlers, and relaxed spacing values.
// Cloudscape Box doesn't type these but passes them through to the DOM element.

type ExtendedBoxProps = Omit<BoxProps, 'padding' | 'margin' | 'display' | 'color'> & {
  [key: string]: unknown;
  style?: React.CSSProperties;
  className?: string;
  onMouseDown?: React.MouseEventHandler;
  onClick?: React.MouseEventHandler;
  children?: React.ReactNode;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  padding?: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  margin?: any;
  display?: string;
  color?: string;
};

// Cast Box to accept extended props (style, className, event handlers, etc.)
// Cloudscape Box doesn't type these but passes them through to the DOM element
const ExtBox = Box as unknown as React.FC<ExtendedBoxProps>;

// Numeric-aware value comparison: treats "5" and "5.0" as equal, "0" and "0.0" as equal, etc.
const areValuesEqual = (val1: unknown, val2: unknown): boolean => {
  // Fast path: strict equality
  if (val1 === val2) return true;
  // JSON.stringify equality for objects/arrays
  const str1 = JSON.stringify(val1);
  const str2 = JSON.stringify(val2);
  if (str1 === str2) return true;
  // Numeric comparison: if both can be parsed as numbers, compare numerically
  const isNumeric = (v: unknown): boolean => {
    if (typeof v === 'number') return true;
    if (typeof v === 'string' && v.trim() !== '') return !Number.isNaN(Number(v));
    return false;
  };
  if (isNumeric(val1) && isNumeric(val2)) {
    return Number(val1) === Number(val2);
  }
  return false;
};

// The path key of an attribute's type setting, after the attribute's own path.
const ATTRIBUTE_TYPE_SUFFIX = '.attributeType';

// Add custom styles for compact form layout
const CUSTOM_STYLES = `
  .expandable-textarea {
    max-height: 250px;
    overflow-y: auto !important;
    resize: vertical;
  }

  /* Schema descriptions are markdown (see FieldDescription). Every block
     element is rendered as a span there, so these rules only have to stop the
     spans stacking and keep code spans legible at help-text size. */
  .config-field-description-block {
    display: block;
  }
  .config-field-description-block + .config-field-description-block {
    margin-top: 4px;
  }
  .config-field-description code,
  .config-field-description-code {
    font-family: Monaco, Menlo, Consolas, monospace;
    font-size: 0.9em;
    padding: 0 3px;
    border-radius: 3px;
    background: rgba(0, 0, 0, 0.06);
  }
  /* A description's list keeps its structure but not its default indent, which
     is sized for body copy rather than for a help slot. */
  .config-field-description ul,
  .config-field-description ol {
    margin: 4px 0;
    padding-left: 18px;
  }

  /* Make form fields more compact */
  .awsui-form-field {
    margin-bottom: 4px !important;
  }
  
  /* Reduce space inside form fields */
  .awsui-form-field-control {
    margin-top: 2px !important;  
  }
  
  /* Minimize space between label and control */
  .awsui-form-field-label {
    margin-bottom: 0 !important;
    padding-bottom: 0 !important;
  }
  
  /* Highlight modified fields */
  .modified-field {
    background-color: rgba(255, 240, 179, 0.2) !important;
    border-left: 3px solid #f2a900 !important;
    padding-left: 8px !important;
    border-radius: 4px !important;
  }
  
  /* Style for the restore default button */
  .restore-default-button {
    margin-left: 8px;
    font-size: 12px;
  }

  /* Unsaved change indicator dot */
  .unsaved-change-dot {
    display: inline-block;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background-color: #0073bb;
    margin-left: 6px;
    vertical-align: middle;
  }

  /* Unsaved change field highlight */
  .unsaved-field {
    border-left: 3px solid #0073bb !important;
    padding-left: 8px !important;
    border-radius: 4px !important;
  }
  
  /* More compact list and nested list styling */
  .awsui-button-icon {
    padding: 2px !important;
    height: auto !important;
    min-height: auto !important;
    display: inline-flex !important;
    align-items: center !important;
  }
  
  /* Make nested lists more compact - target specific AWSUI class patterns */
  .awsui-box,
  div[class*="awsui_box_"],
  div[class*="awsui_root_"],
  div[class*="awsui_p-s_"],
  div[class*="awsui_p-top_"],
  div[class*="awsui_p-bottom_"] {
    margin-top: 0 !important;
    margin-bottom: 0 !important;
    padding-top: 0 !important;
    padding-bottom: 0 !important;
  }
  
  /* Target specific padding for containers */
  div[class*="awsui_p-s_"] {
    padding: 2px !important;
  }
  
  /* Fix box alignment */
  .awsui-box-inline {
    display: inline-flex !important;
    align-items: center !important;
  }
  
  /* Target container tables */
  table, tbody, tr, td {
    margin: 0 !important;
    padding: 0 !important;
  }
  
  /* Target space-between components */
  div[class*="awsui_space-between_"],
  div[class*="awsui_container_"] {
    margin-top: 0 !important;
    margin-bottom: 0 !important;
  }
  
  /* Remove excess padding in list items */
  div[class*="awsui_content-"] {
    padding: 2px !important;
  }
  
  /* Target form field spacing */
  div[class*="awsui_form-field_"] {
    margin-bottom: 4px !important;
  }
  
  /* Indentation visual indicator */
  .list-content-indented {
    border-left: 2px solid #aab7b8;
    margin-left: 12px;
    padding-left: 12px !important;
  }
  
  /* Property indentation style - more subtle than list indentation */
  .property-content-indented {
    border-left: 1px solid #d5dbdb;
    margin-left: 8px;
    padding-left: 8px !important;
  }
  
  /* Add button spacing */
  .list-add-button-container {
    padding: 8px 4px 12px 4px !important;
    margin: 0 0 8px 0 !important;
  }
  
  /* Base add button container styling */
  .list-add-button-container {
    position: relative;
    margin-top: 0 !important;
  }
  
  /* Specific styling for nested list add buttons */
  .property-content-indented .list-add-button-container,
  .list-content-indented .list-content-indented .list-add-button-container {
    padding-top: 8px !important;
    margin-top: 4px !important;
  }
  
  /* List separator styling */
  .list-separator {
    margin: 16px 0 16px 0 !important;
  }
  
  /* Nested list separator - more space without a visible line */
  .property-content-indented .list-separator,
  .list-content-indented .list-content-indented .list-separator {
    margin: 10px 0 6px 0 !important;
  }
`;

// Helper functions outside the component to avoid hoisting issues
const getConstraintText = (property: Record<string, unknown>, intl: IntlShape): string => {
  const constraints: string[] = [];
  if (property.minimum !== undefined) {
    constraints.push(intl.formatMessage(messages.constraintMin, { value: String(property.minimum) }));
  }
  if (property.maximum !== undefined) {
    constraints.push(intl.formatMessage(messages.constraintMax, { value: String(property.maximum) }));
  }
  return constraints.join(', ');
};

// Resizable Columns Component
/** The text an enum dropdown shows for a stored value (see `enumLabels`). */
export const enumOptionLabel = (property: { enumLabels?: Record<string, string> }, value: string): string => {
  const label = property.enumLabels?.[value];
  return typeof label === 'string' && label ? label : value;
};

interface ConfigBuilderProps {
  schema?: Record<string, unknown>;
  formValues?: Record<string, unknown>;
  defaultConfig?: Record<string, unknown> | null;
  mergedConfig?: Record<string, unknown> | null;
  isCustomized?: ((key: string) => boolean) | null;
  onResetToDefault?: ((key: string) => void) | null;
  onChange?: (values: Record<string, unknown>) => void;
  extractionSchema?: Record<string, unknown> | unknown[] | null;
  currentVersionName?: string | null;
  onSchemaChange?: ((schema: unknown, isDirty: boolean) => void) | null;
  onSchemaValidate?: ((isValid: boolean, errors: unknown[]) => void) | null;
  activeTabId?: string;
  /** Called with a tab to show, and for Processing Settings a section to open; without it the editor holds its own tab. */
  onTabChange?: ((tabId: string, options?: { section?: string | null }) => void) | null;
  /** The section of Processing Settings to open, expanded and scrolled to, while that tab is shown. */
  activeSectionId?: string | null;
  showRuleSchema?: boolean;
  ruleSchema?: Record<string, unknown> | unknown[] | null;
  onRuleSchemaChange?: ((schema: unknown, isDirty: boolean) => void) | null;
  onRuleSchemaValidate?: ((isValid: boolean, errors: unknown[]) => void) | null;
  /** What the server found about the policy rules (document-specific values), for the Policy Schema tab. */
  policyRuleFindings?: PolicyRuleFindings | null;
  highlightClassName?: string | null;
  versionDescription?: string;
  onDescriptionChange?: ((description: string) => void) | null;
  /** Show the Routing Rules tab (the profile's routing table), after Policy Schema. */
  showRoutingTab?: boolean;
  /** The profile's `routing` section, as the form holds it. */
  routing?: unknown;
  onRoutingChange?: ((routing: RoutingConfig) => void) | null;
  /** True for anyone but an Admin: the tab then shows the routing rules and offers no action. */
  routingReadOnly?: boolean;
  /** The profile's document classes and policy classes, for a rule's field and policy paths. */
  classes?: unknown;
  policyClasses?: unknown;
  /** What the server refused about the routing table on the last save. */
  routingServerError?: string | null;
  /** The configuration profiles, by name: a routing rule can run a document again under one. */
  profiles?: readonly string[];
  /** Show the Workflow tab (a drawing of what happens to a document), after Routing Rules. */
  showWorkflowTab?: boolean;
  /**
   * Show the settings without letting them change: every input of the Processing Settings tab
   * is read-only, and the list buttons and Restore default are not offered; the Document
   * Schema and Policy Schema editors are read-only too. For a profile that cannot be saved
   * (`default` and the stack-managed profiles), whose page says why.
   */
  readOnly?: boolean;
}

const ConfigBuilder = ({
  schema: sourceSchema = { properties: {} },
  formValues = {},
  defaultConfig = null,
  mergedConfig = null,
  isCustomized = null,
  onResetToDefault = null,
  onChange,
  extractionSchema = null,
  currentVersionName = null,
  onSchemaChange = null,
  onSchemaValidate = null,
  activeTabId: controlledActiveTabId = 'configuration',
  activeSectionId = null,
  onTabChange = null,
  showRuleSchema = false,
  ruleSchema = null,
  onRuleSchemaChange = null,
  onRuleSchemaValidate = null,
  policyRuleFindings = null,
  highlightClassName = null,
  versionDescription = '',
  onDescriptionChange = null,
  showRoutingTab = false,
  routing = null,
  onRoutingChange = null,
  routingReadOnly = true,
  classes = null,
  policyClasses = null,
  routingServerError = null,
  profiles = [],
  showWorkflowTab = false,
  readOnly: readOnlyProfile = false,
}: ConfigBuilderProps): React.JSX.Element => {
  const intl = useIntl();
  // The schema's labels, help text and option names in the UI's language (issue #3061).
  const schema = useMemo(() => localizeConfigSchema(sourceSchema, intl), [sourceSchema, intl]);
  const navigate = useNavigate();
  const { available: generatorAvailable } = useSyntheticDataGenerator();
  const { isAdmin, canWrite, loading: roleLoading } = useUserRole();
  // Whether the controls being rendered are read-only: the whole profile is
  // (`readOnly`), or, while renderField renders an Admin-only setting for a caller who
  // is not an Admin, that setting is. The render helpers run synchronously, so
  // renderField sets and restores it around the subtree, and every control inside
  // picks it up the way it already honours a read-only profile: not editable, but
  // still focusable and read out, with its expand controls working.
  let readOnly = readOnlyProfile;
  // The paths of the Admin-only settings rendered read-only, so updateValue refuses a
  // change under one even from a control that fires onChange while read-only.
  const adminReadOnlyPaths = new Set<string>();
  const isUnderAdminReadOnly = (path: string): boolean =>
    [...adminReadOnlyPaths].some((p) => path === p || path.startsWith(`${p}.`) || path.startsWith(`${p}[`));
  // The profile being edited is hook-only: its model choices offer only LambdaHook, and
  // what has no hook path is disabled or not offered (utils/hook-only-policy.ts).
  const hookOnly = isHookOnlyProfile(formValues);

  // Deep-link to Test Studio with the generate modal pre-filled for this version.
  const goGenerateTestSet = (): void => {
    const params = new URLSearchParams({ tab: 'sets', generate: '1' });
    if (currentVersionName) params.set('version', currentVersionName);
    navigate(`${TEST_STUDIO_PATH}?${params.toString()}`);
  };

  // Track expanded state for all list items across the form - default to collapsed
  const [expandedItems, setExpandedItems] = useState<Record<string, boolean>>({});

  // Track expanded state for collapsible top-level sections
  const [expandedSections, setExpandedSections] = useState<Record<string, boolean>>({});

  // State for add item modals
  const [activeAddModal, setActiveAddModal] = useState<string | null>(null); // Path of the list currently showing add modal
  const [newItemName, setNewItemName] = useState('');
  const [nameError, setNameError] = useState('');
  // For handling dropdown selection in modal
  const [showNameAsDropdown, setShowNameAsDropdown] = useState(false);

  // State for the "expand editor" modal used to edit large text (e.g. prompts) in a
  // roomy full-height textarea instead of the cramped inline field.
  const [expandEditor, setExpandEditor] = useState<{ path: string; label: string; readOnly: boolean } | null>(null);

  // The hook stage whose hook list is adding a routing table, and the routing table a hook
  // list asked the Routing Rules tab to show (`request` changes each time it is asked).
  const [addingTableStage, setAddingTableStage] = useState<string | null>(null);
  const [routingFocus, setRoutingFocus] = useState<{ tableId: string; request: number } | null>(null);

  // The tab shown, and the section of Processing Settings to open: the page's (its URL)
  // when it passes onTabChange, else the editor's own. The Workflow tab, when there is
  // one, is first and is where the editor opens.
  const [localTab, setLocalTab] = useState<{ tabId: string; section: string | null }>({
    tabId: showWorkflowTab ? 'workflow' : 'configuration',
    section: null,
  });
  const activeTabId = onTabChange ? controlledActiveTabId : localTab.tabId;
  const sectionToOpen = onTabChange ? activeSectionId : localTab.section;
  const setActiveTabId = (tabId: string, options?: { section?: string | null }): void => {
    if (onTabChange) {
      if (options) onTabChange(tabId, options);
      else onTabChange(tabId);
    } else {
      setLocalTab({ tabId, section: options?.section ?? null });
    }
  };

  // A routing rule the Workflow tab asked the Routing Rules tab to open.
  const [routingOpenRule, setRoutingOpenRule] = useState<{ tableId: string; ruleId: string } | null>(null);
  // Open the section to open, expanded and scrolled to, whenever Processing Settings is
  // shown with one, also on browser Back or Forward to it. The tab scrolls in its own
  // box, marked data-config-settings.
  useEffect(() => {
    if (!sectionToOpen || activeTabId !== 'configuration') return;
    setExpandedSections((prev) => (prev[sectionToOpen] ? prev : { ...prev, [sectionToOpen]: true }));
    const element = document.querySelector('[data-config-settings]')?.querySelector(`[data-config-section="${CSS.escape(sectionToOpen)}"]`);
    if (element && typeof element.scrollIntoView === 'function') element.scrollIntoView({ block: 'start' });
  }, [sectionToOpen, activeTabId]);

  // Routing tables are an Admin's to change, in the hook lists as in the Routing Rules tab.
  const routingEditable = !routingReadOnly && !!onRoutingChange;
  const openRoutingTable = (tableId: string): void => {
    setRoutingFocus((current) => ({ tableId, request: (current?.request ?? 0) + 1 }));
    setActiveTabId('routing');
  };

  // Opens what a node of the Workflow tab names: its section of Processing Settings,
  // expanded and scrolled to, or its routing table on the Routing Rules tab, with the
  // routing rule open when the node is one.
  const openFromWorkflow = (target: WorkflowTarget): void => {
    if (target.kind === 'routing') {
      if (!showRoutingTab) return;
      setRoutingOpenRule(target.ruleId ? { tableId: target.tableId, ruleId: target.ruleId } : null);
      openRoutingTable(target.tableId);
      return;
    }
    setActiveTabId('configuration', { section: target.section });
  };

  // Component-level function to add a new item with a name
  const addNewItem = (path: string, name: string): void => {
    // Get current values
    const values = getValueAtPath(formValues, path) || [];
    const property = getPropertyFromPath(path);

    // Validate name first
    if (!name || !name.trim()) {
      setNameError(intl.formatMessage(messages.nameRequired));
      return;
    }

    // Check if name already exists
    if ((values as Record<string, unknown>[]).some((item) => item && (item as Record<string, unknown>).name === name.trim())) {
      setNameError(intl.formatMessage(messages.nameExists));
      return;
    }

    // Create a new item with only required properties and meaningful defaults
    let newItem: unknown;
    if (property && property.items && property.items.type === 'object') {
      const newItemObj: Record<string, unknown> = {};
      if (property.items.properties) {
        Object.entries(property.items.properties).forEach(([propKey, propSchema]) => {
          const ps = propSchema as SchemaProperty;
          if (propKey === 'name') {
            // Always include the name
            newItemObj[propKey] = name.trim();
          } else if (ps.enum && ps.enum.length > 0) {
            // Include enum properties with their first option as default
            const [firstEnumValue] = ps.enum;
            newItemObj[propKey] = firstEnumValue;
          } else if (
            ps.default !== undefined &&
            ps.default !== '' &&
            ps.default !== null &&
            !(Array.isArray(ps.default) && (ps.default as unknown[]).length === 0) &&
            !(
              typeof ps.default === 'object' &&
              ps.default !== null &&
              !Array.isArray(ps.default) &&
              Object.keys(ps.default as Record<string, unknown>).length === 0
            )
          ) {
            // Only include properties with meaningful non-empty default values
            newItemObj[propKey] = ps.default;
          }
          // Skip ALL other properties including:
          // - Empty strings, arrays, objects
          // - Properties without defaults
          // - Properties with empty/null defaults
          // They will be added later when the user actually fills them in
        });
      }
      newItem = newItemObj;
    } else {
      newItem = name.trim();
    }

    // Add to values and update
    updateValue(path, [...(values as unknown[]), newItem]);

    // Close modal and reset
    setActiveAddModal(null);
    setNewItemName('');
    setNameError('');
  };

  // Helper to get property definition from path
  const getPropertyFromPath = (path: string): SchemaProperty | null => {
    if (!schema || !schema.properties) return null;

    const pathParts = path.split(/[.[\]]+/).filter(Boolean);
    let current = schema.properties as Record<string, SchemaProperty>;
    let property: SchemaProperty | null = null;

    // Find the property by traversing the schema
    for (let i = 0; i < pathParts.length; i += 1) {
      const part = pathParts[i];

      if (!Number.isNaN(parseInt(part, 10))) {
        // Skip array indices but continue traversing

        continue;
      }

      if (!current[part]) {
        return null;
      }

      property = current[part];

      // Navigate deeper if there are properties
      if (property.properties) {
        current = property.properties as Record<string, SchemaProperty>;
      } else if (property.items && property.items.properties) {
        current = property.items.properties as Record<string, SchemaProperty>;
      }
    }

    return property;
  };

  const getValueAtPath = (obj: Record<string, unknown>, path: string): unknown => {
    const segments = path.split(/[.[\]]+/).filter(Boolean);

    const result = segments.reduce(
      (acc: Record<string, unknown> | undefined, segment: string) => {
        if (acc === null || acc === undefined) {
          return undefined;
        }
        return (acc as Record<string, unknown>)[segment] as Record<string, unknown> | undefined;
      },
      obj as Record<string, unknown> | undefined,
    );

    return result;
  };

  // Normalize string "true"/"false" to booleans. Schema values deserialize from
  // DynamoDB as strings while form state holds real booleans, so a boolean
  // toggle would never strict-equal 'false' without this.
  const normalizeBoolish = (v: unknown): unknown => {
    if (typeof v === 'string' && (v === 'true' || v === 'false')) return v === 'true';
    return v;
  };

  // Resolve a showWhen field in the nearest enclosing scope that defines it.
  // See the showWhen comment on SchemaProperty for why the walk-up exists.
  const resolveShowWhenValue = (fieldPath: string, field: string): unknown => {
    const segments = fieldPath.split('.');
    // Drop the field's own name first, then walk outwards one scope at a time,
    // ending with the bare field name (the form root).
    for (let depth = segments.length - 1; depth >= 0; depth -= 1) {
      const scope = segments.slice(0, depth).join('.');
      const candidate = scope ? `${scope}.${field}` : field;
      const value = getValueAtPath(formValues, candidate);
      if (value !== undefined) return value;
    }
    return undefined;
  };

  // True when every showWhen condition holds (or there are none). Absent values
  // fail a positive condition and pass a negative one: a field that is not in
  // the form cannot equal a required value, and does not equal an excluded one.
  const showWhenPasses = (property: SchemaProperty, fieldPath: string): boolean => {
    if (!property.showWhen || !Array.isArray(property.showWhen)) return true;

    return property.showWhen.every((condition) => {
      if (!condition || typeof condition.field !== 'string') return true;
      const actual = normalizeBoolish(resolveShowWhenValue(fieldPath, condition.field));

      if (condition.notValues !== undefined || condition.not !== undefined) {
        const excluded = (Array.isArray(condition.notValues) ? condition.notValues : [condition.not]).map(normalizeBoolish);
        if (excluded.includes(actual)) return false;
      }

      if (condition.values !== undefined || condition.value !== undefined) {
        const allowed = (Array.isArray(condition.values) ? condition.values : [condition.value]).map(normalizeBoolish);
        if (!allowed.includes(actual)) return false;
      }

      return true;
    });
  };

  const updateValue = (path: string, value: unknown): void => {
    if (readOnlyProfile || isUnderAdminReadOnly(path)) return;
    // Don't create properties for empty/meaningless values, BUT preserve empty arrays
    // as they represent intentional user deletions of list items
    // IMPORTANT: Don't filter out boolean false values - they are meaningful!
    if (
      value === '' ||
      value === null ||
      (typeof value === 'object' && value !== null && !Array.isArray(value) && Object.keys(value).length === 0)
    ) {
      // Instead of setting empty values, check if we should remove the property entirely
      const newValues: Record<string, unknown> = { ...formValues };
      const segments = path.split(/[.[\]]+/).filter(Boolean);
      let current: Record<string, unknown> = newValues;

      // Navigate to the parent of the property we want to delete
      for (let i = 0; i < segments.length - 1; i += 1) {
        if (!current[segments[i]]) {
          // Parent doesn't exist, so we can't delete anything
          return;
        }
        current = current[segments[i]] as Record<string, unknown>; // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop.prototype-pollution-loop - Index from controlled array iteration
      }

      const [lastSegment] = segments.slice(-1);
      // Only delete the property if it exists
      if (current && typeof current === 'object' && lastSegment in current) {
        delete current[lastSegment];
        onChange?.(newValues);
      }
      return;
    }

    // Special handling for empty arrays: preserve them to represent intentional list clearing
    if (Array.isArray(value) && value.length === 0) {
      // Check if this path represents a list field that the user has interacted with
      // We always want to preserve empty arrays as they represent intentional deletions
      const newValues: Record<string, unknown> = { ...formValues };
      const segments = path.split(/[.[\]]+/).filter(Boolean);
      let current: Record<string, unknown> = newValues;

      segments.slice(0, -1).forEach((segment) => {
        if (!current[segment]) {
          // Initialize arrays for list items
          const nextSegment = segments[segments.indexOf(segment) + 1];
          if (nextSegment && !Number.isNaN(parseInt(nextSegment, 10))) {
            current[segment] = [];
          } else {
            current[segment] = {};
          }
        }
        current = current[segment] as Record<string, unknown>; // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop.prototype-pollution-loop - Index from controlled array iteration
      });

      const [lastSegment] = segments.slice(-1);
      current[lastSegment] = value; // Preserve the empty array
      onChange?.(newValues);
      return;
    }

    const newValues: Record<string, unknown> = { ...formValues };
    const segments = path.split(/[.[\]]+/).filter(Boolean);
    let current: Record<string, unknown> = newValues;

    segments.slice(0, -1).forEach((segment) => {
      if (!current[segment]) {
        // Initialize arrays for list items
        const nextSegment = segments[segments.indexOf(segment) + 1];
        if (nextSegment && !Number.isNaN(parseInt(nextSegment, 10))) {
          current[segment] = [];
        } else {
          current[segment] = {};
        }
      }
      current = current[segment] as Record<string, unknown>; // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop.prototype-pollution-loop - Index from controlled array iteration
    });

    const [lastSegment] = segments.slice(-1);
    current[lastSegment] = value;
    onChange?.(newValues);
  };

  // Define renderField first as a function declaration
  function renderField(key: string, property: SchemaProperty, path = ''): React.JSX.Element | null {
    const currentPath = path ? `${path}.${key}` : key;
    const value = getValueAtPath(formValues, currentPath);

    // For objects with properties, ensure the object exists in formValues.
    // Two exceptions, for different reasons:
    //
    // - A `ghostGroup` object is a purely visual grouping whose own key never
    //   exists in the data (its children render at the parent path), so its
    //   value is always undefined — it must still render.
    // - ⚠️ An object with a `sectionLabel` is an AUTHORED group, and its own key
    //   being absent is an ordinary state: nothing writes a nested object until
    //   one of its fields is edited, and `updateValue` deletes an object again
    //   once its last field is cleared. Hiding the group then makes every field
    //   inside it unreachable — the user cannot set a value because the control
    //   is not rendered, and nothing says why. Each call's `modality` is
    //   permanently in that state: both its flags default to empty. Children
    //   read their own schema defaults when the parent is absent, so rendering
    //   is safe.
    //
    //   ⚠️ Gated on `sectionLabel` itself rather than on an opt-in flag, so a
    //   group added later cannot forget it. That is wider than the one field
    //   that exposed the problem, deliberately: the reasoning above holds
    //   identically for every authored group, so a per-group flag would just be
    //   the same bug waiting on whichever group got written without one.
    const isGhostGroupObject = property.ghostGroup === true || property.ghostGroup === 'true';
    const isAuthoredGroup = Boolean(property.sectionLabel);
    if (property.type === 'object' && property.properties && value === undefined && !isGhostGroupObject && !isAuthoredGroup) {
      return null;
    }

    // Generic cross-section hide: hide this field when an ABSOLUTE-path field
    // matches a value (composes with dependsOn — both must pass to render).
    // Unlike dependsOn (sibling-first), hideWhen.field is always resolved from
    // the form root, so a field in one top-level section can be hidden based on
    // a setting in another (e.g. hide unused confidence inference fields when
    // extraction.confidence.mode === "integrated").
    if (property.hideWhen) {
      const hideVal = getValueAtPath(formValues, property.hideWhen.field);
      if (normalizeBoolish(hideVal) === normalizeBoolish(property.hideWhen.value)) {
        return null;
      }
    }

    // n-condition show gate; composes with dependsOn and hideWhen.
    if (!showWhenPasses(property, currentPath)) {
      return null;
    }

    // Check dependencies FIRST, before any rendering - applies to all field types
    if (property.dependsOn) {
      const dependencyField = property.dependsOn.field;
      const dependencyValues = Array.isArray(property.dependsOn.values) ? property.dependsOn.values : [property.dependsOn.value];

      let dependencyPath;

      // Special handling for nested attributes looking for attributeType
      if (
        dependencyField === 'attributeType' &&
        (currentPath.includes('groupAttributes[') || currentPath.includes('listItemTemplate.itemAttributes['))
      ) {
        // For nested attributes, attributeType is in the parent attribute, not the nested attribute itself
        if (currentPath.includes('groupAttributes[')) {
          // For groupAttributes: classes[0].attributes[1].groupAttributes[0].field
          // -> classes[0].attributes[1].attributeType
          const attributeMatch = currentPath.match(/^(.+\.attributes\[\d+\])\.groupAttributes/);
          dependencyPath = attributeMatch ? attributeMatch[1] + ATTRIBUTE_TYPE_SUFFIX : null;
        } else if (currentPath.includes('listItemTemplate.itemAttributes[')) {
          // For listItemTemplate: classes[0].attributes[1].listItemTemplate.itemAttributes[0].field
          // -> classes[0].attributes[1].attributeType
          const attributeMatch = currentPath.match(/^(.+\.attributes\[\d+\])\.listItemTemplate\.itemAttributes/);
          dependencyPath = attributeMatch ? attributeMatch[1] + ATTRIBUTE_TYPE_SUFFIX : null;
        }

        if (!dependencyPath) {
          console.warn(`Could not resolve attributeType dependency path for nested attribute: ${currentPath}`);
          return null; // Hide field if we can't resolve the dependency
        }
      } else {
        // Normal dependency resolution: first try sibling (same parent), then fall back to top-level
        const parentPath = currentPath.substring(0, currentPath.lastIndexOf('.'));
        const siblingPath = parentPath.length > 0 ? `${parentPath}.${dependencyField}` : dependencyField;
        // Check if the sibling path resolves to a value; if not, try top-level
        if (getValueAtPath(formValues, siblingPath) !== undefined) {
          dependencyPath = siblingPath;
        } else {
          // Fall back to top-level field (e.g., use_aws_blueprints is at root, not inside assessment)
          dependencyPath = dependencyField;
        }
      }

      // Get the current value of the dependency field
      const dependencyValue = getValueAtPath(formValues, dependencyPath);

      // Special handling for boolean dependencies
      let normalizedDependencyValue = dependencyValue;
      let normalizedDependencyValues = dependencyValues;

      // If the dependency field is expected to be boolean, normalize the values
      if (dependencyValues.some((v) => typeof v === 'boolean') || typeof dependencyValue === 'boolean') {
        // Convert string representations to boolean
        if (typeof dependencyValue === 'string') {
          if (dependencyValue === 'true') {
            normalizedDependencyValue = true;
          } else if (dependencyValue === 'false') {
            normalizedDependencyValue = false;
          } else {
            normalizedDependencyValue = dependencyValue;
          }
        }

        // Normalize the expected values array
        normalizedDependencyValues = dependencyValues.map((v) => {
          if (typeof v === 'string') {
            if (v === 'true') {
              return true;
            }
            if (v === 'false') {
              return false;
            }
            return v;
          }
          return v;
        });
      }

      // Capability-based dependency: show only when the dependency model ID
      // supports a reasoning-effort control (OpenAI GPT-5.x or effort-capable
      // Claude). Used for reasoning_effort, which spans multiple model families.
      if (property.dependsOn.reasoningCapable) {
        if (!modelSupportsReasoningEffort(dependencyValue)) {
          return null; // Don't render this field
        }
      } else if (typeof property.dependsOn.valuePrefix === 'string') {
        // Prefix-based dependency: show only when the dependency value starts
        // with a given string.
        const valuePrefix = property.dependsOn.valuePrefix;
        if (typeof dependencyValue !== 'string' || !dependencyValue.startsWith(valuePrefix)) {
          return null; // Don't render this field
        }
      } else if (normalizedDependencyValue === undefined || !normalizedDependencyValues.includes(normalizedDependencyValue)) {
        // If dependency value doesn't match any required values, hide this field
        return null; // Don't render this field
      }
    }

    // While the role is loading nothing is marked, so an Admin never sees a read-only flash.
    const adminReadOnly = (property.adminOnly === true || property.adminOnly === 'true') && !isAdmin && !roleLoading;
    const enclosingReadOnly = readOnly;
    if (adminReadOnly) {
      readOnly = true;
      adminReadOnlyPaths.add(currentPath);
    }
    let rendered: React.JSX.Element | null;
    try {
      if (property.type === 'list' || property.type === 'array') {
        rendered = renderListField(key, property, currentPath);
      } else if (property.type === 'object') {
        rendered = renderObjectField(key, property, path);
      } else {
        rendered = renderInputField(key, property, value, currentPath);
      }
    } finally {
      readOnly = enclosingReadOnly;
    }
    if (rendered && adminReadOnly) {
      // The server refuses the change anyway; this keeps the editor from offering it.
      return <AdminOnlySetting group={property.type === 'object'}>{rendered}</AdminOnlySetting>;
    }
    return rendered;
  }

  function renderObjectField(key: string, property: SchemaProperty, path: string): React.JSX.Element | null {
    if (!property.properties) {
      return null;
    }

    // Get the full path for this object
    const fullPath = path ? `${path}.${key}` : key;

    // Calculate nesting level for indentation
    const nestLevel = Number(property.nestLevel) || 0;

    // Check if this is a top-level object (path is empty)
    const isTopLevel = path === '';

    // Sort properties by their order attribute if present
    const getSortedObjectProperties = (properties: Record<string, SchemaProperty>) => {
      const entries = Object.entries(properties);
      // Add an order property if not present (default to 999)
      const withOrder = entries.map(([propKey, propSchema]) => ({
        propKey,
        propSchema,
        order: getOrderWeight(propSchema.order),
      }));
      // Sort by order
      return withOrder.sort((a, b) => a.order - b.order);
    };

    // For top-level objects with sectionLabel, we shouldn't add a container here
    // as it's already being added in renderTopLevelProperty
    if (property.sectionLabel && isTopLevel) {
      // Pre-render fields and filter out nulls to avoid empty Box wrappers causing whitespace
      const renderedFields = getSortedObjectProperties(property.properties)
        .map(({ propKey, propSchema }) => {
          const rendered = renderField(propKey, propSchema, fullPath);
          return rendered ? <ExtBox key={propKey}>{rendered}</ExtBox> : null;
        })
        .filter(Boolean);

      return <SpaceBetween size="s">{renderedFields}</SpaceBetween>;
    }

    // A `ghostGroup: true` object is a PURELY VISUAL grouping — its children render at
    // the PARENT path (not nested under this key), so grouping labels like "Model
    // parameters" / "Prompts" don't change any config path. childPath below picks the
    // parent for ghost groups and the normal nested path otherwise.
    const isGhostGroup = property.ghostGroup === true || property.ghostGroup === 'true';
    const childPath = isGhostGroup ? path : fullPath;

    // Always-open nested group: `collapsible: false` on a nested sectionLabel object
    // renders a bold header with its fields always visible (no expand control). Used
    // for feature groups whose master toggle should never be hidden behind a collapse
    // (e.g. Confidence Assessment, Bounding-box Geometry, Missing vs Blank Fields).
    if (property.sectionLabel && !isTopLevel && property.collapsible === false) {
      const sectionTitle = property.sectionLabel as string;
      const groupDescription = property.description as string | undefined;
      return (
        <ExtBox margin={{ top: '8px', bottom: '8px' }}>
          <ExtBox borderBottom="divider-light" style={{ marginBottom: '6px' }}>
            <ExtBox fontWeight="bold" fontSize="body-m" display="inline-block">
              {sectionTitle}
            </ExtBox>
          </ExtBox>
          {groupDescription && (
            <ExtBox fontSize="body-s" color="text-body-secondary" style={{ marginBottom: '6px' }}>
              <FieldDescription>{groupDescription}</FieldDescription>
            </ExtBox>
          )}
          <SpaceBetween size="s">
            {getSortedObjectProperties(property.properties).map(({ propKey, propSchema }) => {
              return <ExtBox key={propKey}>{renderField(propKey, propSchema, childPath)}</ExtBox>;
            })}
          </SpaceBetween>
        </ExtBox>
      );
    }

    // For nested objects with sectionLabel, use the same styling as list headers
    if (property.sectionLabel && !isTopLevel) {
      const sectionTitle = property.sectionLabel as string;
      const objectKey = `object:${fullPath}`;

      // Toggle expansion state
      const toggleExpand = () => {
        setExpandedItems((prev) => ({
          ...prev,
          [objectKey]: !prev[objectKey],
        }));
      };

      // Determine the default expanded state. `defaultExpanded: true` starts open;
      // `expandWhen: {field, value}` opens the section when a sibling field matches
      // (e.g. open "Agentic Extraction" when its `enabled` toggle is true) so the
      // active configuration isn't hidden behind a collapsed header.
      let defaultExpanded = property.defaultExpanded === true || property.defaultExpanded === 'true';
      if (property.expandWhen) {
        const siblingValue = getValueAtPath(formValues, `${fullPath}.${property.expandWhen.field}`);
        if (areValuesEqual(siblingValue, property.expandWhen.value)) {
          defaultExpanded = true;
        }
      }

      // User's explicit toggle (if any) wins; otherwise fall back to the default.
      const isExpanded = expandedItems[objectKey] !== undefined ? expandedItems[objectKey] === true : defaultExpanded;

      // Object header similar to list header
      const objectHeader = (
        <ExtBox
          padding={{ left: `${nestLevel * 16}px`, top: '0', bottom: '0' }}
          borderBottom="divider-light"
          backgroundColor="background-paper-default"
          borderRadius="xs"
          style={{ minHeight: '24px', marginBottom: '2px' }}
        >
          <ExtBox
            display="flex"
            alignItems="center"
            justifyContent="space-between"
            onClick={toggleExpand}
            style={{ cursor: 'pointer', padding: '2px 0' }}
          >
            <ExtBox display="flex" alignItems="center" flexDirection="row" className="awsui-box-inline">
              <Button
                variant="icon"
                iconName={isExpanded ? 'caret-down-filled' : 'caret-right-filled'}
                onClick={(e) => {
                  e.stopPropagation();
                  toggleExpand();
                }}
                ariaLabel={intl.formatMessage(isExpanded ? messages.collapseSection : messages.expandSection)}
              />
              <ExtBox fontWeight="bold" fontSize="body-m" marginLeft="xxs" display="inline-block">
                {sectionTitle}
              </ExtBox>
            </ExtBox>
          </ExtBox>
        </ExtBox>
      );

      // A nested section's own `description` renders as help text at the top of the
      // expanded content (matches the always-open group path above).
      const nestedDescription = property.description as string | undefined;

      // Object content - only shown when expanded. Ghost groups render children at the
      // parent path (childPath) so the grouping doesn't change any config path.
      const objectContent = isExpanded && (
        <ExtBox padding={{ left: `${nestLevel * 50 + 200}px`, top: '0' }} className="list-content-indented">
          {nestedDescription && (
            <ExtBox fontSize="body-s" color="text-body-secondary" style={{ marginBottom: '6px' }}>
              <FieldDescription>{nestedDescription}</FieldDescription>
            </ExtBox>
          )}
          <SpaceBetween size="s">
            {getSortedObjectProperties(property.properties).map(({ propKey, propSchema }) => {
              return <ExtBox key={propKey}>{renderField(propKey, propSchema, childPath)}</ExtBox>;
            })}
          </SpaceBetween>
        </ExtBox>
      );

      return (
        <ExtBox margin={{ top: '8px', bottom: '8px' }}>
          {objectHeader}
          {objectContent}
        </ExtBox>
      );
    }

    // Default compact layout for objects without sectionLabel
    return (
      <ExtBox padding="s">
        <SpaceBetween size="xs">
          {getSortedObjectProperties(property.properties).map(({ propKey, propSchema }) => {
            const nestedPropSchema: SchemaProperty =
              propSchema.type === 'list' || propSchema.type === 'array' ? { ...propSchema, nestLevel: nestLevel + 1 } : propSchema;
            return <ExtBox key={propKey}>{renderField(propKey, nestedPropSchema, fullPath)}</ExtBox>;
          })}
        </SpaceBetween>
      </ExtBox>
    );
  }

  function renderListField(key: string, property: SchemaProperty, path: string): React.JSX.Element {
    // Dependencies are now checked in the main renderField function

    const values = (getValueAtPath(formValues, path) || []) as Record<string, unknown>[];

    // The post-step hook list of OCR, Classification and Policy rule validation also lists
    // the routing tables that run among its Lambda hooks, in run order. Extraction's lists
    // its tables after its Lambda hooks: they run once, after the sections.
    const hookStage = key === 'postHook' ? hookStageOfPath(path) : undefined;
    const hookRouting = hookStage ? readRouting(routing) : null;
    const hookEntries = hookStage && hookRouting ? hookListOrder(values, hookRouting, hookStage) : null;
    const listCount = hookEntries ? hookEntries.length : values.length;
    const arrangeHookList = (lambdaItems: React.JSX.Element[]): React.ReactNode => {
      if (!hookEntries || !hookRouting) return lambdaItems;
      const entries = hookEntries.map((entry) => {
        if (entry.kind === 'lambda') return { key: `lambda-${entry.index}`, content: lambdaItems[entry.index] };
        const table = hookRouting.tables[entry.index];
        return {
          key: `table-${table.id}-${entry.index}`,
          content: (
            <RoutingTableHookRow
              table={table}
              hasLambdaHooks={values.length > 0}
              onOpen={() => openRoutingTable(table.id)}
              onRemove={routingEditable ? () => onRoutingChange?.(unplaceTable(hookRouting, entry.index)) : undefined}
            />
          ),
        };
      });
      return <HookRunOrder entries={entries} />;
    };

    // Opens the dialog that adds an item to this list.
    const openAddItem = (): void => {
      setActiveAddModal(path);
      setNewItemName('');
      setNameError('');

      // Check if name field has enum property for dropdown
      const propertyDefinition = getPropertyFromPath(path);
      const hasEnumForName = propertyDefinition?.items?.properties?.name?.enum !== undefined;
      setShowNameAsDropdown(hasEnumForName);

      // If it's a dropdown with enum values, set the default value to the first option
      if (hasEnumForName && propertyDefinition?.items?.properties?.name?.enum && propertyDefinition.items.properties.name.enum.length > 0) {
        setNewItemName(propertyDefinition.items.properties.name.enum[0]);
      }
    };

    // Add debug info

    // Get list item display settings from schema metadata
    const columnCount = property.columns ? parseInt(String(property.columns), 10) : 2;
    const nestLevel = Number(property.nestLevel) || 0;
    const nextNestLevel = nestLevel + 1;

    // Get list labels
    const listLabel = (property.listLabel as string) || key.charAt(0).toUpperCase() + key.slice(1);
    const itemLabel = (property.itemLabel as string) || key.charAt(0).toUpperCase() + key.slice(1).replace(/s$/, '');

    // Check if any item in this list is customized
    const hasCustomizedItems = values.some((item: Record<string, unknown>, index: number) => {
      if (!item || !(item as Record<string, unknown>).name) return false;
      const itemPath = `${path}[${index}]`;
      // Check if the item itself or any of its properties are customized
      return isCustomized?.(itemPath);
    });

    // Create unique key for this list's expanded state
    const listKey = `list:${path}`;

    // Toggle expansion of list
    const toggleListExpand = () => {
      setExpandedItems((prev) => ({
        ...prev,
        [listKey]: !prev[listKey],
      }));
    };

    // Check if list is expanded - default to collapsed
    const isListExpanded = expandedItems[listKey] === true;

    // List header with expand/collapse icon and label in the same row
    const listHeader = (
      <ExtBox
        padding={{ left: `${nestLevel * 16}px`, top: '0', bottom: '0' }}
        borderBottom="divider-light"
        backgroundColor={hasCustomizedItems ? 'background-paper-info-emphasis' : 'background-paper-default'}
        borderRadius="xs"
        style={{ minHeight: '24px', marginBottom: '2px' }}
      >
        <ExtBox
          display="flex"
          alignItems="center"
          justifyContent="space-between"
          onClick={toggleListExpand}
          style={{ cursor: 'pointer', padding: '2px 0' }}
        >
          <ExtBox display="flex" alignItems="center" flexDirection="row" className="awsui-box-inline">
            <Button
              variant="icon"
              iconName={isListExpanded ? 'caret-down-filled' : 'caret-right-filled'}
              onClick={(e) => {
                // Stop propagation to prevent double-toggle
                e.stopPropagation();
                toggleListExpand();
              }}
              ariaLabel={intl.formatMessage(isListExpanded ? messages.collapseList : messages.expandList)}
            />
            <ExtBox fontWeight="bold" fontSize="body-m" marginLeft="xxs" display="inline-block">
              {intl.formatMessage(messages.listHeading, { label: listLabel, count: listCount })}
              {hasCustomizedItems && (
                <ExtBox as="span" color="text-status-info" fontSize="body-s" fontWeight="normal" marginLeft="xs">
                  <FormattedMessage {...messages.customized} />
                </ExtBox>
              )}
            </ExtBox>
          </ExtBox>
        </ExtBox>
      </ExtBox>
    );

    // List content with items - only shown when expanded
    const itemsContent = isListExpanded && (
      <ExtBox padding={{ left: `${nestLevel * 50 + 200}px`, top: '0' }} className="list-content-indented">
        <SpaceBetween size="xs" {...({ size: 'none' } as Record<string, unknown>)}>
          {listCount === 0 && (
            <ExtBox fontStyle="italic" color="text-body-secondary" padding="xs">
              <FormattedMessage {...messages.noItems} />
            </ExtBox>
          )}

          {arrangeHookList(
            values.map((item, index) => {
              const itemPath = `${path}[${index}]`;
              const isLastItem = index === values.length - 1;

              return (
                <ExtBox
                  key={`${itemPath}-${index}`}
                  borderBottom="divider-light"
                  padding={{ bottom: 'none', top: '0' }}
                  style={{
                    marginTop: '1px',
                    marginBottom: isLastItem ? '8px' : '1px',
                  }}
                >
                  {/* Item header showing the item name prominently */}
                  <ExtBox
                    padding={{ top: '0', bottom: '0', left: '4px', right: '4px' }}
                    backgroundColor="background-paper-default"
                    borderBottom="divider-light"
                    style={{
                      marginBottom: '2px',
                      borderTopLeftRadius: '4px',
                      borderTopRightRadius: '4px',
                      minHeight: '22px',
                    }}
                  >
                    <ExtBox display="flex" alignItems="center" style={{ padding: '1px 0' }}>
                      <ExtBox display="flex" alignItems="center" className="awsui-box-inline">
                        {/* Delete button - moved to the left of the label */}
                        <Button
                          variant="icon"
                          iconName="remove"
                          onClick={() => {
                            const newValues = [...values];
                            newValues.splice(index, 1);
                            updateValue(path, newValues);
                          }}
                          ariaLabel={intl.formatMessage(messages.removeItem)}
                          disabled={readOnly}
                        />

                        <ExtBox
                          fontWeight="bold"
                          fontSize="body-m"
                          color={isCustomized?.(`${itemPath}`) ? 'text-status-info' : 'text-body-default'}
                          display="inline-block"
                        >
                          {String(
                            (item as Record<string, unknown>).name ||
                              intl.formatMessage(messages.itemNumbered, { label: itemLabel, number: index + 1 }),
                          )}
                          {isCustomized?.(`${itemPath}`) && (
                            <ExtBox as="span" fontSize="body-s" fontWeight="normal" marginLeft="xs" color="text-status-info">
                              <FormattedMessage {...messages.customized} />
                            </ExtBox>
                          )}
                        </ExtBox>
                      </ExtBox>
                    </ExtBox>
                  </ExtBox>

                  {/* Content area with property fields and nested lists - no extra row for delete button */}
                  <ExtBox padding={{ top: 'none', bottom: 'none', left: '40px' }} className="property-content-indented">
                    <ExtBox flex="1">
                      {property.items?.type === 'object' ? (
                        (() => {
                          // First, get all property entries sorted by their order if available
                          const propEntries = Object.entries((property.items?.properties || {}) as Record<string, SchemaProperty>)
                            .map(([propKey, prop]) => ({
                              propKey,
                              prop,
                              order: getOrderWeight(prop.order),
                            }))
                            .sort((a, b) => a.order - b.order);

                          // Function to check if a field should be visible (not hidden by dependencies)
                          const isFieldVisible = (propKey: string, propSchema: SchemaProperty) => {
                            if (!showWhenPasses(propSchema, `${itemPath}.${propKey}`)) return false;
                            if (!propSchema.dependsOn) return true;

                            const dependencyField = propSchema.dependsOn.field;
                            const dependencyValues = Array.isArray(propSchema.dependsOn.values)
                              ? propSchema.dependsOn.values
                              : [propSchema.dependsOn.value];

                            let dependencyPath;
                            const fieldPath = `${itemPath}.${propKey}`;

                            // Special handling for nested attributes looking for attributeType
                            if (
                              dependencyField === 'attributeType' &&
                              (fieldPath.includes('groupAttributes[') || fieldPath.includes('listItemTemplate.itemAttributes['))
                            ) {
                              if (fieldPath.includes('groupAttributes[')) {
                                const attributeMatch = fieldPath.match(/^(.+\.attributes\[\d+\])\.groupAttributes/);
                                dependencyPath = attributeMatch ? attributeMatch[1] + ATTRIBUTE_TYPE_SUFFIX : null;
                              } else if (fieldPath.includes('listItemTemplate.itemAttributes[')) {
                                const attributeMatch = fieldPath.match(/^(.+\.attributes\[\d+\])\.listItemTemplate\.itemAttributes/);
                                dependencyPath = attributeMatch ? attributeMatch[1] + ATTRIBUTE_TYPE_SUFFIX : null;
                              }
                            } else {
                              const parentPath = fieldPath.substring(0, fieldPath.lastIndexOf('.'));
                              dependencyPath = parentPath.length > 0 ? `${parentPath}.${dependencyField}` : dependencyField;
                            }

                            if (!dependencyPath) return false;

                            const dependencyValue = getValueAtPath(formValues, dependencyPath);
                            return dependencyValue !== undefined && dependencyValues.includes(dependencyValue);
                          };

                          // Separate regular fields from special fields (lists, objects with dependencies)
                          const regularProps: { propKey: string; propSchema: SchemaProperty }[] = [];
                          const specialProps: { propKey: string; propSchema: SchemaProperty }[] = []; // For lists, objects with dependsOn, or objects with sectionLabel

                          // Identify and separate the fields, filtering out hidden ones
                          propEntries.forEach(({ propKey, prop: propSchema }: { propKey: string; prop: SchemaProperty }) => {
                            if (
                              propSchema.type === 'list' ||
                              propSchema.type === 'array' ||
                              (propSchema.type === 'object' && (propSchema.dependsOn || propSchema.sectionLabel))
                            ) {
                              specialProps.push({ propKey, propSchema });
                            } else if (isFieldVisible(propKey, propSchema)) {
                              // Only include regular fields that are actually visible
                              regularProps.push({ propKey, propSchema });
                            }
                          });

                          // Enhanced column distribution algorithm - only for visible fields
                          const distributeFieldsToColumns = (
                            fields: { propKey: string; propSchema: SchemaProperty }[],
                            numColumns: number,
                          ): {
                            columns: { propKey: string; propSchema: SchemaProperty }[][];
                            descriptionField: { propKey: string; propSchema: SchemaProperty } | undefined;
                            actualColumnCount: number;
                          } => {
                            // Create columns array
                            const columns: { propKey: string; propSchema: SchemaProperty }[][] = Array.from(
                              { length: numColumns },
                              (): { propKey: string; propSchema: SchemaProperty }[] => [],
                            );

                            // Special handling for description field - it should span full width if it exists
                            const descriptionField = fields.find(({ propKey }) => propKey === 'description');
                            const nonDescriptionFields = fields.filter(({ propKey }) => propKey !== 'description');

                            // Calculate optimal column count based on actual field count
                            const actualColumnCount = Math.min(numColumns, Math.max(1, nonDescriptionFields.length));

                            // Distribute non-description fields evenly across columns using round-robin
                            nonDescriptionFields.forEach((field, fieldIndex) => {
                              const targetColumn = fieldIndex % actualColumnCount;
                              columns[targetColumn].push(field);
                            });

                            // Return only the columns that have content
                            const nonEmptyColumns = columns.slice(0, actualColumnCount);

                            return {
                              columns: nonEmptyColumns,
                              descriptionField,
                              actualColumnCount,
                            };
                          };

                          const {
                            columns: fieldColumns,
                            descriptionField,
                            actualColumnCount,
                          } = distributeFieldsToColumns(regularProps, columnCount);

                          // Calculate maximum rows needed
                          const maxRows = Math.max(...fieldColumns.map((col) => col.length));

                          // Render the regular fields using HTML table for guaranteed columns
                          const renderedRegularFields = (
                            <ExtBox padding="0" style={{ margin: 0 }}>
                              <table style={{ width: '100%', borderCollapse: 'separate', borderSpacing: '4px 0', margin: 0 }}>
                                <tbody style={{ margin: 0, padding: 0 }}>
                                  {/* Render description field first if it exists, spanning full width */}
                                  {descriptionField && (
                                    <tr key="description-row">
                                      <td colSpan={actualColumnCount} style={{ verticalAlign: 'top' }}>
                                        <ExtBox padding="0">
                                          {renderField(descriptionField.propKey, descriptionField.propSchema, itemPath)}
                                        </ExtBox>
                                      </td>
                                    </tr>
                                  )}

                                  {/* Render fields in balanced columns - only create rows with content */}
                                  {maxRows > 0 &&
                                    Array.from({ length: maxRows })
                                      .map((_, rowIndex) => {
                                        // Check if this row has any actual content
                                        const rowHasContent = fieldColumns.some((column) => {
                                          const field = column[rowIndex];
                                          return field && field.propKey !== 'name';
                                        });

                                        // Skip empty rows
                                        if (!rowHasContent) {
                                          return null;
                                        }

                                        return (
                                          <tr key={`row-${rowIndex}`}>
                                            {fieldColumns
                                              .map((column, colIndex) => {
                                                const field = column[rowIndex];

                                                // Skip name field - already shown in header
                                                if (field && field.propKey === 'name') {
                                                  return null;
                                                }

                                                // Only render cells that have actual content
                                                if (!field) {
                                                  return null;
                                                }

                                                const { propKey, propSchema } = field;

                                                return (
                                                  <td
                                                    key={`${propKey}-${colIndex}-${rowIndex}`}
                                                    style={{
                                                      verticalAlign: 'top',
                                                      width: `${100 / actualColumnCount}%`,
                                                      padding: '0 4px',
                                                    }}
                                                  >
                                                    <ExtBox padding="0">{renderField(propKey, propSchema, itemPath)}</ExtBox>
                                                  </td>
                                                );
                                              })
                                              .filter(Boolean)}
                                          </tr>
                                        );
                                      })
                                      .filter(Boolean)}
                                </tbody>
                              </table>
                            </ExtBox>
                          );

                          // Render any special fields (lists, objects with dependencies)
                          const renderedSpecialFields = specialProps.map(
                            ({ propKey, propSchema }: { propKey: string; propSchema: SchemaProperty }) => {
                              // Configure nested field with proper indentation
                              const nestedProps: SchemaProperty = {
                                ...propSchema,
                                // Add 1 to nestLevel for each nesting level with higher multiplier
                                nestLevel: nextNestLevel + 1, // Increase nesting level for better visual distinction
                                // Explicitly set columns for nested fields
                                columns: propSchema.columns || 2,
                              };

                              return (
                                <ExtBox key={propKey} padding={{ top: '0', bottom: '8px' }} width="100%" margin={{ bottom: '4px' }}>
                                  {renderField(propKey, nestedProps, itemPath)}
                                </ExtBox>
                              );
                            },
                          );

                          // Return both the regular fields and any special fields
                          return (
                            <ExtBox style={{ margin: 0, padding: 0 }}>
                              {renderedRegularFields}
                              {renderedSpecialFields.length > 0 && (
                                <>
                                  {regularProps.length > 0 && <ExtBox padding="4px 0" margin="4px 0" />}
                                  <ExtBox padding="0">{renderedSpecialFields}</ExtBox>
                                </>
                              )}
                            </ExtBox>
                          );
                        })()
                      ) : (
                        // Simple list item (non-object)
                        <ExtBox padding="xs">
                          {renderInputField(`${key}[${index}]`, property.items as SchemaProperty, values[index], itemPath)}
                        </ExtBox>
                      )}
                    </ExtBox>
                  </ExtBox>
                </ExtBox>
              );
            }),
          )}

          {/* Space before add button - only use visual separator for top-level lists */}
          <ExtBox
            className="list-separator"
            padding="0"
            margin="16px 0"
            style={{ borderTop: nestLevel === 0 ? '1px solid #e0e0e0' : 'none' }}
          />

          {/* Add new item button */}
          <ExtBox className="list-add-button-container" display="flex" alignItems="center">
            <ExtBox style={{ width: '24px', display: 'inline-block' }}>
              {/* This empty box provides the same spacing as the delete button */}
            </ExtBox>
            {hookStage && hookRouting ? (
              <AddHookMenu
                onAddLambda={openAddItem}
                onAddTable={() => setAddingTableStage(hookStage)}
                routing={hookRouting}
                stage={hookStage}
                readOnly={!routingEditable}
                disabled={readOnly}
              />
            ) : (
              <Button iconName="add-plus" disabled={readOnly} onClick={openAddItem}>
                <FormattedMessage {...messages.addItem} values={{ label: itemLabel }} />
              </Button>
            )}
          </ExtBox>
        </SpaceBetween>
      </ExtBox>
    );

    // Combine header and content
    return (
      <ExtBox margin={{ top: '8px', bottom: '8px' }}>
        {listHeader}
        {itemsContent}
      </ExtBox>
    );
  }

  function renderInputField(key: string, property: SchemaProperty, value: unknown, path: string): React.JSX.Element {
    // `readOnly` is restored once renderField returns, so a handler that runs later
    // reads this copy, taken while the field renders.
    const readOnlyAtRender = readOnly;
    // Special handling for fields with default values
    let displayValue = value;

    // Show attributeType as "simple" when unset. Display only: the stored value is not changed
    if (key === 'attributeType' && (value === undefined || value === null || value === '')) {
      displayValue = 'simple';
    }

    // Show a boolean field's schema default when unset. Display only: the stored value is not changed
    if (property.type === 'boolean' && property.default !== undefined && (value === undefined || value === null)) {
      displayValue = property.default;
    }

    // In a hook-only profile: what this setting may hold (null for a setting it leaves alone).
    const hookRule = hookOnly ? hookOnlyFieldRule(path) : null;
    const hookDisabled = hookRule?.kind === 'refused_feature';

    // Dependencies are now checked in the main renderField function

    // If this is an object type, it should be rendered as an object field, not an input field
    if (property.type === 'object') {
      return renderObjectField(key, property, path.substring(0, path.lastIndexOf('.')) || '') ?? <></>;
    }

    let input;

    // Add debug info

    // Check if we're trying to render an array as an input field (which would be incorrect)
    if (Array.isArray(value) && (property.type === 'array' || property.type === 'list')) {
      console.warn(`Attempting to render array as input field at path: ${path}`, value);
      return renderListField(key, property, path);
    }

    // Check if this field is customized (different from default) using saved config
    let isFieldCustomized = false;
    isFieldCustomized = isCustomized?.(path) ?? false;

    // Check if current form value differs from default (for "Restore to default" button visibility)
    // This uses formValues (live edits) vs defaultConfig, so the button hides immediately after restoring
    // Uses numeric-aware comparison so "5" and "5.0" are treated as equal
    let isFormValueDifferentFromDefault = false;
    if (defaultConfig) {
      const defaultValue = getValueAtPath(defaultConfig, path);
      const formValue = getValueAtPath(formValues, path);
      isFormValueDifferentFromDefault = !areValuesEqual(formValue, defaultValue);
    }

    // Check if current form value differs from last-saved config (for unsaved change indicator)
    let hasUnsavedChange = false;
    if (mergedConfig) {
      const savedValue = getValueAtPath(mergedConfig, path);
      const formValue = getValueAtPath(formValues, path);
      hasUnsavedChange = !areValuesEqual(formValue, savedValue);
    }

    // Show "Restore default" whenever this field currently differs from the stack
    // default — either as a live form edit (isFormValueDifferentFromDefault) or a
    // saved customization (isFieldCustomized, the same signal that paints the yellow
    // "modified" highlight, so the button always accompanies it). We require only a
    // known defaultConfig to revert to; handleRestoreDefault falls back to reverting
    // the form value directly when onResetToDefault isn't wired. It is not offered at
    // all on a profile that cannot be saved (`readOnly`), where a restored value could
    // not be kept.
    const showRestoreDefault = !readOnly && (isFormValueDifferentFromDefault || isFieldCustomized) && !!defaultConfig;

    // Check if this is a 'name' field inside an array item by looking for array indices in path
    const isNameInArray =
      key === 'name' &&
      (/\[\d+\]/.test(path) || // Bracket notation - array[0]
        /\.\d+\./.test(path) || // Dot notation with property after - array.0.property
        /\.\d+$/.test(path)); // Dot notation at end - array.0

    // Create a handler for restoring default value (LOCAL ONLY - requires Save to persist)
    const handleRestoreDefault = () => {
      if (onResetToDefault) {
        // resetToDefault returns { path, defaultValue } synchronously
        const result = onResetToDefault(path) as unknown as { path: string; defaultValue: unknown } | void;
        if (result && (result as { defaultValue: unknown }).defaultValue !== undefined) {
          updateValue((result as { path: string }).path, (result as { defaultValue: unknown }).defaultValue);
        } else if (defaultConfig) {
          // Fallback: get default value directly
          const defaultValue = getValueAtPath(defaultConfig, path);
          if (defaultValue !== undefined) {
            updateValue(path, defaultValue);
          }
        }
      } else if (defaultConfig) {
        // Manual restore if onResetToDefault is not provided
        const defaultValue = getValueAtPath(defaultConfig, path);
        if (defaultValue !== undefined) {
          updateValue(path, defaultValue);
        }
      }
    };

    // For name fields inside arrays, use a read-only display instead of an editable input
    if (isNameInArray) {
      input = (
        <ExtBox
          padding="s"
          style={{
            border: '1px solid #ccc',
            borderRadius: '4px',
            backgroundColor: '#f0f0f0',
            color: '#333',
            minHeight: '32px',
            display: 'flex',
            alignItems: 'center',
          }}
        >
          <span>{value !== undefined && value !== null ? String(value) : ''}</span>
        </ExtBox>
      );
    } else if (property.enum) {
      const labelFor = (opt: string): string => enumOptionLabel(property, opt);
      let choices = property.enum as string[];
      // An empty escalation model calls no Bedrock model (the server accepts it), so it stays offered.
      if (hookRule?.kind === 'hookable') choices = [...(hookRule.emptyAllowed ? [''] : []), HOOK_ONLY_POLICY.lambdaHookModel];
      else if (hookRule?.kind === 'rejected_option') choices = choices.filter((opt) => !isRejectedValue(hookRule, opt));
      input = (
        <Select
          selectedOption={{ value: String(displayValue || ''), label: labelFor(String(displayValue || '')) }}
          onChange={({ detail }) => updateValue(path, detail.selectedOption.value)}
          options={choices.map((opt: string) => ({ value: opt, label: labelFor(opt) }))}
          disabled={hookDisabled}
          readOnly={readOnly}
        />
      );
    } else if (
      property.format !== 'single-line' &&
      // A DECLARED scalar type beats the path-name heuristic below. That heuristic
      // exists to give free-text fields a roomy editor, but it matched on the path,
      // so a boolean whose name merely ENDS in "prompt" was rendered as a textarea:
      // `extraction.forced_tool.fallback_to_prompt` and
      // `extraction.agentic.restate_schema_in_system_prompt` both shipped as free
      // text where every other true/false setting is a toggle. Typing anything into
      // one stored a STRING, and the backend config model only accepts the
      // spellings pydantic reads as a bool: `off` happened to work, while `disabled`
      // — or an empty box, or `yes ` with a trailing space — is a ValidationError on
      // the config rather than a setting.
      !['boolean', 'number', 'integer'].includes(String(property.type)) &&
      (property.format === 'textarea' ||
        property.format === 'text-area' || // back-compat alias for 'textarea'
        path.toLowerCase().includes('prompt') ||
        path.toLowerCase().includes('description'))
    ) {
      // Prompt fields hold large, structured text (placeholders, <<CACHEPOINT>>),
      // so give them more rows and an "Expand editor" affordance that opens a
      // roomy full-height editor modal. Plain descriptions stay compact.
      const isPromptField = path.toLowerCase().includes('prompt');
      input = (
        <SpaceBetween size="xxs">
          <Textarea
            value={displayValue !== undefined && displayValue !== null ? String(displayValue) : ''}
            onChange={({ detail }) => updateValue(path, detail.value)}
            rows={isPromptField ? 8 : 3}
            className="expandable-textarea"
            disabled={hookDisabled}
            readOnly={readOnly}
          />
          {isPromptField && (
            <Box textAlign="right">
              <Button
                variant="inline-link"
                iconName="expand"
                onClick={() => setExpandEditor({ path, label: getFieldLabel(key, property), readOnly: readOnlyAtRender })}
              >
                <FormattedMessage {...messages.expandEditor} />
              </Button>
            </Box>
          )}
        </SpaceBetween>
      );
    } else if (property.type === 'boolean') {
      // The Blueprint-mode toggle (use_aws_blueprints, use_bda before it) changes the
      // entire pipeline shape (step-by-step OCR/Classification/Extraction vs. one AWS
      // managed blueprint service). Surface an inline warning (S4) when the pending
      // value differs from what's saved, so the large section swap isn't a silent surprise.
      const isUseBda = isBlueprintModeFlagPath(path);
      const savedUseBda = isUseBda && mergedConfig ? usesAwsBlueprints(mergedConfig) : undefined;
      const useBdaChanged = isUseBda && savedUseBda !== undefined && savedUseBda !== !!displayValue;
      // A hook-only profile cannot turn on an option with no hook path (Blueprint mode),
      // but a profile that already has it on can still turn it off.
      const toggleRefused = hookDisabled || (isRejectedValue(hookRule, !displayValue) && !isRejectedValue(hookRule, !!displayValue));
      const toggle = (
        <Toggle
          checked={!!displayValue}
          onChange={({ detail }) => updateValue(path, detail.checked)}
          disabled={toggleRefused}
          readOnly={readOnly}
        />
      );
      input = useBdaChanged ? (
        <SpaceBetween size="xs">
          {toggle}
          <Alert type="warning">
            <BlueprintModeChangeWarning turnedOn={!!displayValue} formValues={formValues} />
          </Alert>
        </SpaceBetween>
      ) : (
        toggle
      );
    } else if (property.type === 'array' || property.type === 'list') {
      // This should not happen if renderField is working correctly
      console.error(`Incorrectly trying to render array as input field: ${path}`);
      return renderListField(key, property, path);
    } else {
      input = (
        <Input
          value={displayValue !== undefined && displayValue !== null ? String(displayValue) : ''}
          type={property.type === 'number' ? 'number' : 'text'}
          {...({ min: property.minimum, max: property.maximum } as Record<string, unknown>)}
          onChange={({ detail }) => {
            let finalValue: string | number = detail.value;
            if (property.type === 'number' && detail.value !== '') {
              finalValue = Number(detail.value);
            }
            updateValue(path, finalValue);
          }}
          placeholder={undefined}
          disabled={hookDisabled}
          readOnly={readOnly}
        />
      );
    }

    // Concise label from title/humanized key; the full description renders as
    // lighter help text under the field (Cloudscape FormField `description`).
    const displayText = getFieldLabel(key, property);
    const fieldDescription = (property.description as string) || undefined;
    const constraints = getConstraintText(property, intl);

    // Input on the left; the "Restore default" action inline on the right (only
    // when the current value differs from default). Kept in the control row so it
    // renders reliably regardless of FormField description/constraint slots.
    const inputWithActions = (
      <ExtBox display="flex" alignItems="center">
        <ExtBox flex="1">{input}</ExtBox>
        {showRestoreDefault && (
          <Button variant="link" onClick={handleRestoreDefault} className="restore-default-button" iconName="undo">
            <FormattedMessage {...messages.restoreDefault} />
          </Button>
        )}
      </ExtBox>
    );

    // Use standard constraints, after what a hook-only profile says about the field.
    const hookNotes = hookRule ? hookOnlyNotes(hookRule, displayValue, Boolean(property.enum)) : null;
    const finalConstraints = hookNotes?.constraint ? (
      <>
        {hookNotes.constraint}
        {constraints.length > 0 ? ` ${constraints}` : null}
      </>
    ) : constraints.length > 0 ? (
      constraints
    ) : undefined;

    // Build CSS class: modified-field (different from default), unsaved-field (unsaved edit)
    const fieldClasses = ['compact-form-field'];
    if (isFieldCustomized) fieldClasses.push('modified-field');
    if (hasUnsavedChange) fieldClasses.push('unsaved-field');

    // Build label with unsaved change dot indicator
    const labelContent = hasUnsavedChange ? (
      <span>
        {displayText}
        <span className="unsaved-change-dot" title={intl.formatMessage(messages.unsavedChange)} />
      </span>
    ) : (
      displayText
    );

    return (
      <FormField
        label={labelContent}
        // `undefined`, not an always-present element: FieldDescription renders
        // null for blank text, but Cloudscape reads a truthy `description` as
        // present and reserves its spacing. See the same guard below.
        description={fieldDescription?.trim() ? <FieldDescription>{fieldDescription}</FieldDescription> : undefined}
        constraintText={finalConstraints}
        warningText={hookNotes?.warning}
        stretch
        className={fieldClasses.join(' ')}
      >
        {inputWithActions}
      </FormField>
    );
  }

  // Create a sorted list of properties based on their order attribute
  const getSortedProperties = () => {
    const entries = Object.entries((schema?.properties || {}) as Record<string, SchemaProperty>);

    // Add an order property if not present (default to 999)
    const withOrder = entries.map(([key, prop]) => ({
      key,
      property: prop,
      order: getOrderWeight(prop.order),
    }));

    // Sort by order
    return withOrder.sort((a, b) => a.order - b.order);
  };

  // Check if a property needs a container with section header
  const shouldUseContainer = (_key: string, property: SchemaProperty) => {
    return property.sectionLabel && (property.type === 'object' || property.type === 'list' || property.type === 'array');
  };

  // Render each top-level property
  const renderTopLevelProperty = ({ key, property }: { key: string; property: SchemaProperty }) => {
    if (!showWhenPasses(property, key)) {
      return null;
    }
    // Check top-level dependsOn before rendering (hides entire sections when dependency not met)
    if (property.dependsOn) {
      const depField = property.dependsOn.field;
      const depValues = Array.isArray(property.dependsOn.values) ? property.dependsOn.values : [property.dependsOn.value];
      const currentValue = getValueAtPath(formValues, depField);
      // Handle boolean comparison: normalize string "true"/"false" to actual booleans
      let normalizedValue = currentValue;
      if (typeof currentValue === 'string' && (currentValue === 'true' || currentValue === 'false')) {
        normalizedValue = currentValue === 'true';
      }
      const normalizedDepValues = depValues.map((v) => {
        if (typeof v === 'string' && (v === 'true' || v === 'false')) return v === 'true';
        return v;
      });
      if (!normalizedDepValues.includes(normalizedValue)) {
        return null;
      }
    }

    // If property should have a section container, wrap it
    if (shouldUseContainer(key, property)) {
      const sectionTitle = property.sectionLabel as string;
      // A top-level section's own `description` renders as help text under the
      // heading (schema-driven, so every section gets it uniformly). Cloudscape
      // exposes native slots: ExpandableSection.headerDescription and
      // Header.description.
      const sectionDescription = property.description as string | undefined;

      // Support collapsible top-level sections via schema property `collapsible: true`
      // defaultExpanded controls whether section starts expanded (defaults to true for backward compat)
      if (property.collapsible === true || property.collapsible === 'true') {
        const defaultExpanded = property.defaultExpanded === true || property.defaultExpanded === 'true'; // default to collapsed
        const isExpanded = expandedSections[key] !== undefined ? expandedSections[key] : defaultExpanded;

        return (
          <div key={key} data-config-section={key}>
            <ExpandableSection
              variant="container"
              headerText={sectionTitle}
              headerDescription={sectionDescription ? stripInlineMarkdown(sectionDescription) : undefined}
              expanded={isExpanded}
              onChange={({ detail }) => {
                setExpandedSections((prev) => ({ ...prev, [key]: detail.expanded }));
              }}
            >
              <ExtBox padding="s">{renderField(key, property)}</ExtBox>
            </ExpandableSection>
          </div>
        );
      }

      return (
        <div key={key} data-config-section={key}>
          <Container
            header={
              <Header
                variant="h3"
                description={sectionDescription?.trim() ? <FieldDescription>{sectionDescription}</FieldDescription> : undefined}
              >
                {sectionTitle}
              </Header>
            }
          >
            <ExtBox padding="s">{renderField(key, property)}</ExtBox>
          </Container>
        </div>
      );
    }

    // If it's an array/list with sectionLabel but not caught by shouldUseContainer
    if (property.sectionLabel && (property.type === 'array' || property.type === 'list')) {
      console.warn(`Property ${key} has sectionLabel but wasn't wrapped in container`, property);
    }

    // Default rendering
    return <ExtBox key={key}>{renderField(key, property)}</ExtBox>;
  };

  return (
    <ExtBox style={{ height: '70vh' }} padding="s">
      <style>{CUSTOM_STYLES}</style>
      <Tabs
        activeTabId={activeTabId}
        onChange={({ detail }) => setActiveTabId(detail.activeTabId)}
        tabs={[
          // The Workflow tab comes first, and is where the page opens.
          ...(showWorkflowTab
            ? [
                {
                  id: 'workflow',
                  label: <FormattedMessage {...messages.workflowTab} />,
                  content: (
                    <ExtBox style={{ height: 'calc(70vh - 60px)', overflow: 'auto' }} padding="s">
                      <WorkflowTab formValues={formValues} onOpen={openFromWorkflow} />
                    </ExtBox>
                  ),
                },
              ]
            : []),
          {
            id: 'configuration',
            label: intl.formatMessage(messages.processingSettingsTab),
            content: (
              <ExtBox style={{ height: 'calc(70vh - 60px)', overflow: 'auto' }} padding="s" data-config-settings="">
                <SpaceBetween size="l">
                  {/* Version Description Field */}
                  <FormField
                    label={intl.formatMessage(messages.profileDescriptionLabel)}
                    description={intl.formatMessage(messages.profileDescriptionHint)}
                    errorText={
                      versionDescription && versionDescription.length > 200 ? intl.formatMessage(messages.profileDescriptionTooLong) : ''
                    }
                  >
                    <Input
                      value={versionDescription}
                      onChange={({ detail }) => onDescriptionChange?.(detail.value)}
                      placeholder={intl.formatMessage(messages.profileDescriptionPlaceholder)}
                      invalid={!!versionDescription && versionDescription.length > 200}
                      readOnly={readOnly}
                    />
                  </FormField>

                  {getSortedProperties().map(renderTopLevelProperty)}
                </SpaceBetween>
              </ExtBox>
            ),
          },
          {
            id: 'extraction-schema',
            label: intl.formatMessage(messages.documentSchemaTab),
            content: (
              <SpaceBetween size="s">
                {generatorAvailable && (
                  <Box float="right">
                    <GenerateTestSetButton canWrite={canWrite} onClick={goGenerateTestSet} />
                  </Box>
                )}
                <ExtBox style={{ height: 'calc(70vh - 60px)' }}>
                  {/* The class editor's model overrides follow the profile's hook-only setting. */}
                  <HookOnlyProfileContext.Provider value={hookOnly}>
                    <SchemaBuilder
                      key={`schema-${currentVersionName || 'default'}`}
                      initialSchema={extractionSchema as Record<string, unknown> | null}
                      onChange={onSchemaChange}
                      onValidate={onSchemaValidate}
                      readOnly={readOnly}
                    />
                  </HookOnlyProfileContext.Provider>
                </ExtBox>
              </SpaceBetween>
            ),
          },
          // Only show Policy Schema tab for Pattern2
          ...(showRuleSchema
            ? [
                {
                  id: 'rule-schema',
                  label: intl.formatMessage(messages.policySchemaTab),
                  content: (
                    <ExtBox style={{ height: 'calc(70vh - 60px)' }}>
                      <SchemaBuilder
                        initialSchema={ruleSchema as Record<string, unknown> | null}
                        onChange={onRuleSchemaChange}
                        onValidate={onRuleSchemaValidate}
                        isRuleSchema={true}
                        highlightClassName={highlightClassName}
                        policyRuleFindings={policyRuleFindings}
                        readOnly={readOnly}
                      />
                    </ExtBox>
                  ),
                },
              ]
            : []),
          // The label is a message component, so it needs the locale provider only
          // when the tab is shown.
          ...(showRoutingTab
            ? [
                {
                  id: 'routing',
                  label: <FormattedMessage {...messages.routingTab} />,
                  // Kept mounted once shown, so an open routing rule dialog, a label being
                  // edited and the last test on a document survive a change of tab.
                  contentRenderStrategy: 'lazy' as const,
                  content: (
                    <ExtBox style={{ height: 'calc(70vh - 60px)', overflow: 'auto' }} padding="s">
                      <HookOnlyProfileContext.Provider value={hookOnly}>
                        <RoutingLayout
                          routing={routing}
                          onChange={(next) => onRoutingChange?.(next)}
                          readOnly={routingReadOnly || !onRoutingChange}
                          reviewRoutingEnabled={normalizeBoolish(getValueAtPath(formValues, 'hitl.enabled')) === true}
                          // The rule of idp_common.config.feature_flags.policy_rule_validation_enabled,
                          // on the form's values: the stage is on unless it is switched off, and it
                          // runs only for a profile that has policies.
                          policyRuleValidationEnabled={
                            normalizeBoolish(getValueAtPath(formValues, 'rule_validation.enabled')) !== false &&
                            Array.isArray(formValues.policy_classes) &&
                            formValues.policy_classes.length > 0
                          }
                          blueprintMode={usesAwsBlueprints(formValues)}
                          onOpenProcessingSettings={() => setActiveTabId('configuration')}
                          classes={classes}
                          policyClasses={policyClasses}
                          defaults={defaultConfig?.routing}
                          profileName={currentVersionName || 'default'}
                          profiles={profiles}
                          serverError={routingServerError}
                          focusTableId={routingFocus?.tableId ?? null}
                          focusRequest={routingFocus?.request ?? 0}
                          openRule={routingOpenRule}
                          onRuleOpened={() => setRoutingOpenRule(null)}
                          tabShown={activeTabId === 'routing'}
                        />
                      </HookOnlyProfileContext.Provider>
                    </ExtBox>
                  ),
                },
              ]
            : []),
        ]}
      />

      {/* Adding a routing table to a step's hook list */}
      {addingTableStage && (
        <AddRoutingTableModal
          visible
          routing={readRouting(routing)}
          stage={addingTableStage}
          blueprintMode={usesAwsBlueprints(formValues)}
          onDismiss={() => setAddingTableStage(null)}
          onAdd={(index, order) => {
            onRoutingChange?.(placeTable(readRouting(routing), index, addingTableStage, order));
            setAddingTableStage(null);
          }}
        />
      )}

      {/* Global modal for adding new items */}
      <Modal
        visible={!!activeAddModal}
        onDismiss={() => setActiveAddModal(null)}
        header={
          activeAddModal && getPropertyFromPath(activeAddModal)?.itemLabel
            ? intl.formatMessage(messages.addNewItemHeader, { label: String(getPropertyFromPath(activeAddModal)?.itemLabel) })
            : intl.formatMessage(messages.addItemHeader)
        }
        footer={
          <ExtBox float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setActiveAddModal(null)}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={() => activeAddModal && addNewItem(activeAddModal, newItemName)}>
                <FormattedMessage {...messages.add} />
              </Button>
            </SpaceBetween>
          </ExtBox>
        }
      >
        {activeAddModal && (
          <FormField
            label={intl.formatMessage(messages.nameLabel)}
            description={getPropertyFromPath(activeAddModal)?.items?.properties?.name?.description || intl.formatMessage(messages.nameHint)}
            errorText={nameError}
          >
            {showNameAsDropdown ? (
              // Dropdown select for enum values
              <Select
                selectedOption={{
                  value: newItemName || '',
                  label: newItemName || '',
                }}
                onChange={({ detail }) => {
                  setNewItemName(detail.selectedOption.value ?? '');
                  setNameError('');
                }}
                options={
                  getPropertyFromPath(activeAddModal)?.items?.properties?.name?.enum?.map((opt) => ({
                    value: opt,
                    label: opt,
                  })) || []
                }
              />
            ) : (
              // Text input for regular string values
              <Input
                value={newItemName}
                onChange={({ detail }) => {
                  setNewItemName(detail.value);
                  if (detail.value.trim()) {
                    setNameError('');
                  }
                }}
                placeholder={intl.formatMessage(messages.namePlaceholder)}
              />
            )}
          </FormField>
        )}
      </Modal>

      {/* Expand editor for large text fields (prompts): a roomy full-height editor
          that writes straight back to the same form path as the inline textarea. */}
      <Modal
        visible={!!expandEditor}
        onDismiss={() => setExpandEditor(null)}
        size="max"
        header={
          expandEditor
            ? intl.formatMessage(messages.editFieldHeader, { label: expandEditor.label })
            : intl.formatMessage(messages.editHeader)
        }
        footer={
          <ExtBox float="right">
            <Button variant="primary" onClick={() => setExpandEditor(null)}>
              <FormattedMessage {...messages.done} />
            </Button>
          </ExtBox>
        }
      >
        {expandEditor && (
          <Textarea
            value={((): string => {
              const v = getValueAtPath(formValues, expandEditor.path);
              return v !== undefined && v !== null ? String(v) : '';
            })()}
            onChange={({ detail }) => updateValue(expandEditor.path, detail.value)}
            rows={28}
            readOnly={readOnlyProfile || expandEditor.readOnly}
          />
        )}
      </Modal>
    </ExtBox>
  );
};

export default ConfigBuilder;
