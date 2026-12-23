// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The view switch of the pages that edit one document both as a form (or table) and as
 * raw JSON or YAML: the configuration profile page, Pricing and Model Limits. One compact
 * drop-down instead of a segmented control per page, so the three read and behave the
 * same. It follows the single-select ButtonDropdown pattern of the edit screen's section
 * picker: checkbox items, the current view as the button's text.
 */

import React from 'react';
import { ButtonDropdown } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

/** The views a page may offer. */
export type ViewMode = 'form' | 'table' | 'json' | 'yaml';

const messages = defineMessages<{
  form: NoMessageValues;
  table: NoMessageValues;
  json: NoMessageValues;
  yaml: NoMessageValues;
  ariaLabel: { readonly view: string };
}>({
  form: {
    id: 'common.viewMode.form',
    defaultMessage: 'Form View',
    description:
      'View switch on the configuration profile and Pricing pages: the option, and the button text while chosen, that shows the settings as a guided form.',
  },
  table: {
    id: 'common.viewMode.table',
    defaultMessage: 'Table View',
    description:
      'View switch on the Model Limits page: the option, and the button text while chosen, that shows the limits as an editable table.',
  },
  json: {
    id: 'common.viewMode.json',
    defaultMessage: 'JSON View',
    description:
      'View switch on the configuration profile, Pricing and Model Limits pages: the option, and the button text while chosen, that shows the settings as raw JSON in an editor.',
  },
  yaml: {
    id: 'common.viewMode.yaml',
    defaultMessage: 'YAML View',
    description:
      'View switch on the configuration profile, Pricing and Model Limits pages: the option, and the button text while chosen, that shows the settings as raw YAML in an editor.',
  },
  ariaLabel: {
    id: 'common.viewMode.ariaLabel',
    defaultMessage: 'View: {view}',
    description: 'Screen-reader name of the view switch drop-down. {view} is the name of the view shown now, for example "Form View".',
  },
});

const MODE_MESSAGES: Record<ViewMode, TypedMessageDescriptor<NoMessageValues>> = {
  form: messages.form,
  table: messages.table,
  json: messages.json,
  yaml: messages.yaml,
};

export interface ViewModeDropdownProps {
  /** The view shown now. */
  value: ViewMode;
  /** The views offered, in order. */
  modes: readonly ViewMode[];
  onChange: (mode: ViewMode) => void;
  disabled?: boolean;
}

const ViewModeDropdown = ({ value, modes, onChange, disabled = false }: ViewModeDropdownProps): React.JSX.Element => {
  const intl = useIntl();
  const current = intl.formatMessage(MODE_MESSAGES[value]);
  return (
    <ButtonDropdown
      ariaLabel={intl.formatMessage(messages.ariaLabel, { view: current })}
      disabled={disabled}
      expandToViewport
      items={modes.map((mode) => ({
        id: mode,
        text: intl.formatMessage(MODE_MESSAGES[mode]),
        itemType: 'checkbox' as const,
        checked: mode === value,
      }))}
      onItemClick={({ detail }) => {
        const next = modes.find((mode) => mode === detail.id);
        if (next && next !== value) onChange(next);
      }}
    >
      {current}
    </ButtonDropdown>
  );
};

export default ViewModeDropdown;
