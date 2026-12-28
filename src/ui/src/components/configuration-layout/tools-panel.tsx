// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type MessageTag, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

/** Renders a `<strong>...</strong>` element value: a UI label named inside a sentence. */
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

/** Renders a `<code>...</code>` element value: a configuration value written as it is stored. */
const code = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;

const messages = defineMessages<{
  editingTabsAndPreview: { readonly strong: MessageTag };
  savingAndActions: { readonly strong: MessageTag };
  header: NoMessageValues;
  learnMore: NoMessageValues;
  linkConfiguration: NoMessageValues;
  linkProfiles: NoMessageValues;
  linkBestPractices: NoMessageValues;
  linkSchemaMigration: NoMessageValues;
  linkClassification: NoMessageValues;
  linkClassificationMigration: NoMessageValues;
  intro: NoMessageValues;
  versionsHeading: NoMessageValues;
  versionsBody: { readonly strong: MessageTag };
  classificationHeading: NoMessageValues;
  classificationBody: { readonly strong: MessageTag; readonly code: MessageTag };
  editingHeading: NoMessageValues;
  editingViews: { readonly strong: MessageTag };
  editingDefaults: { readonly strong: MessageTag };
}>({
  header: {
    id: 'configuration.toolsPanel.header',
    defaultMessage: 'Configuration',
    description: 'Heading of the Configuration info panel.',
  },
  learnMore: {
    id: 'configuration.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Configuration info panel: heading of the list of documentation links.',
  },
  linkConfiguration: {
    id: 'configuration.toolsPanel.linkConfiguration',
    defaultMessage: 'Configuration',
    description: 'Configuration info panel: link to the documentation page about configuration.',
  },
  linkProfiles: {
    id: 'configuration.toolsPanel.linkProfiles',
    defaultMessage: 'Configuration Profiles',
    description: 'Configuration info panel: link to the documentation page about configuration profiles.',
  },
  linkBestPractices: {
    id: 'configuration.toolsPanel.linkBestPractices',
    defaultMessage: 'Configuration Best Practices',
    description: 'Configuration info panel: link to the documentation page of configuration best practices.',
  },
  linkSchemaMigration: {
    id: 'configuration.toolsPanel.linkSchemaMigration',
    defaultMessage: 'JSON Schema Migration',
    description: 'Configuration info panel: link to the documentation page about migrating configurations to JSON Schema.',
  },
  linkClassification: {
    id: 'configuration.toolsPanel.linkClassification',
    defaultMessage: 'Classification',
    description: 'Configuration info panel: link to the documentation page about classification.',
  },
  linkClassificationMigration: {
    id: 'configuration.toolsPanel.linkClassificationMigration',
    defaultMessage: 'Classification settings in v0.6.13',
    description: 'Configuration info panel: link to the migration guide for the classification settings that changed in release v0.6.13.',
  },
  intro: {
    id: 'configuration.toolsPanel.intro',
    defaultMessage:
      'View and edit the configuration that drives document processing — models, prompts, document classes, and each pipeline stage (OCR, Classification, Extraction, and optional steps like Summarization and Evaluation).',
    description: 'Configuration info panel: first paragraph.',
  },
  versionsHeading: {
    id: 'configuration.toolsPanel.versionsHeading',
    defaultMessage: 'Versions',
    description: 'Configuration info panel: heading of the section about configuration profiles.',
  },
  versionsBody: {
    id: 'configuration.toolsPanel.versionsBody',
    defaultMessage:
      'Each configuration is a self-contained <strong>profile</strong>. The <strong>default</strong> profile is managed by the stack and is read-only — it is overwritten on stack upgrades. To customize it, click <strong>Create profile</strong> in the <strong>Configuration Profiles</strong> table and copy <strong>default</strong> (or any other profile) into a new, editable one. Use that same table to open, activate, compare, import, or delete profiles.',
    description:
      'Configuration info panel, "Versions" section. "default" is the name of a profile; keep it as is. <strong>Create profile</strong> is a button label and <strong>Configuration Profiles</strong> the table heading, shown in bold.',
  },
  classificationHeading: {
    id: 'configuration.toolsPanel.classificationHeading',
    defaultMessage: 'Classification',
    description: 'Configuration info panel: heading of the section about classification settings.',
  },
  classificationBody: {
    id: 'configuration.toolsPanel.classificationBody',
    defaultMessage:
      'Classification settings are grouped by the model call that uses them. <strong>Strategy</strong> picks <strong>Split and classify together (one call)</strong> (one call finds the section boundaries and the classes) or <strong>Split first, then classify each section</strong> (a splitting call finds the boundaries, then section classification classifies each section), and only the calls that strategy makes are shown. Those two labels are stored as <code>strategy: combined</code> and <code>strategy: split_then_classify</code>, which is what the JSON and YAML views show and what an uploaded file must use. A profile saved before v0.6.13 is converted when it is read; its model and parameters are copied into every call, so each can then be changed on its own.',
    description:
      'Configuration info panel, "Classification" section. Each <strong> phrase is a field or choice label of the classification settings, shown in bold; each <code> phrase is a stored value and stays as it is.',
  },
  editingHeading: {
    id: 'configuration.toolsPanel.editingHeading',
    defaultMessage: 'Editing',
    description: 'Configuration info panel: heading of the section about editing a configuration.',
  },
  editingViews: {
    id: 'configuration.toolsPanel.editingViews',
    defaultMessage:
      'Switch between <strong>Form View</strong> (guided fields with inline help), <strong>JSON View</strong>, and <strong>YAML View</strong> (raw editing) using the view toggle.',
    description: 'Configuration info panel, "Editing" list item. Each <strong> phrase is a choice of the view toggle, shown in bold.',
  },
  editingDefaults: {
    id: 'configuration.toolsPanel.editingDefaults',
    defaultMessage:
      'Edited fields show an orange dot; a per-field <strong>Restore default</strong> resets a single value. An unsaved-changes banner offers <strong>Discard changes</strong>, and the app warns you before navigating away with unsaved edits.',
    description: 'Configuration info panel, "Editing" list item. Each <strong> phrase is a button label, shown in bold.',
  },
  savingAndActions: {
    id: 'configuration.toolsPanel.savingAndActions',
    defaultMessage:
      '<strong>Save changes</strong> persists your edits to an editable version. <strong>Refresh</strong> reloads the saved configuration from the server. Additional actions (Export, Save as default, Restore default (All), and the blueprint syncs of Blueprint mode) are in the <strong>Actions</strong> menu.',
    description:
      'Configuration info panel, "Editing" list item. Each <strong> phrase is the label of a button or menu on the Configuration page, shown in bold; the names in parentheses are items of the Actions menu.',
  },
  editingTabsAndPreview: {
    id: 'configuration.toolsPanel.editingTabsAndPreview',
    defaultMessage:
      "The <strong>Processing Settings</strong> tab holds the processing steps' settings (OCR, classification, extraction, assessment, summarization, review routing and the rest). Use the <strong>Document Schema</strong> and <strong>Policy Schema</strong> tabs to edit document classes and validation rules, and the <strong>Preview prompts</strong> button to see what each step's prompt includes, with your configuration values filled in. The preview shows which placeholders a step carries and which it leaves empty; it is not the exact bytes of the request.",
    description:
      'Configuration info panel, "Editing" list item. Each <strong> phrase is the label of a tab or button on the Configuration page, shown in bold.',
  },
});

const ToolsPanel = (): React.JSX.Element => (
  <HelpPanel
    header={
      <h2>
        <FormattedMessage {...messages.header} />
      </h2>
    }
    footer={
      <div>
        <h3>
          <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
        </h3>
        <ul>
          <li>
            <a href={`${DOCS_BASE_URL}/configuration/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkConfiguration} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/configuration-versions/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkProfiles} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/idp-configuration-best-practices/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkBestPractices} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/json-schema-migration/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkSchemaMigration} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/classification/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkClassification} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/migration-v0612-to-v0613/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkClassificationMigration} />
            </a>
          </li>
        </ul>
      </div>
    }
  >
    <div>
      <p>
        <FormattedMessage {...messages.intro} />
      </p>

      <h3>
        <FormattedMessage {...messages.versionsHeading} />
      </h3>
      <p>
        <FormattedMessage {...messages.versionsBody} values={{ strong }} />
      </p>

      <h3>
        <FormattedMessage {...messages.classificationHeading} />
      </h3>
      <p>
        <FormattedMessage {...messages.classificationBody} values={{ strong, code }} />
      </p>

      <h3>
        <FormattedMessage {...messages.editingHeading} />
      </h3>
      <ul>
        <li>
          <FormattedMessage {...messages.editingViews} values={{ strong }} />
        </li>
        <li>
          <FormattedMessage {...messages.editingTabsAndPreview} values={{ strong }} />
        </li>
        <li>
          <FormattedMessage {...messages.editingDefaults} values={{ strong }} />
        </li>
        <li>
          <FormattedMessage {...messages.savingAndActions} values={{ strong }} />
        </li>
      </ul>
    </div>
  </HelpPanel>
);

export default ToolsPanel;
