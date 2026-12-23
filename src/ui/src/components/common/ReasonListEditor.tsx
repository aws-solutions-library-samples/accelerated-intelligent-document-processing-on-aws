// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The one editor of a queue's reason lists, one per review result, on Cloudscape's
// AttributeEditor. `plain` lists (reject and release reasons) are texts: the reason is
// sent and stored as written. `keyed` lists (accepted reasons) give each reason a stable
// key, which routing rules test as `review_reason`, and a label; `keyed-target` lists
// (reroute reasons) add the target the reason sends the document to: a queue (offered
// from `queueOptions`) or a named external team, typed in.
//
// A new reason's key is filled in from its label until the Admin edits it, and can be
// changed only until the list is saved: a saved key is what routing rules name.
// Problems are shown on the row (required, a duplicate, the key rule, the target) and
// reported to the form through `reasonListErrors`, which the dialog checks before saving.
import React from 'react';
import { AttributeEditor, Autosuggest, Box, Input } from '@cloudscape-design/components';
import { defineMessages, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';

import { REASON_KEY_PATTERN, reasonKeyFromLabel, uniqueKey } from '../review-queues/reason-lists';

export type ReasonListKind = 'plain' | 'keyed' | 'keyed-target';

/** One reason of a list. `saved` reasons keep their key; `keyEdited` stops the key following the label. */
export interface ReasonListItem {
  key: string;
  label: string;
  target?: string;
  saved?: boolean;
  keyEdited?: boolean;
}

export const DEFAULT_MAX_REASONS = 20;

const messages = defineMessages<{
  add: NoMessageValues;
  remove: NoMessageValues;
  removeAria: { readonly label: string };
  label: NoMessageValues;
  key: NoMessageValues;
  target: NoMessageValues;
  targetPlaceholder: NoMessageValues;
  empty: NoMessageValues;
  required: NoMessageValues;
  duplicate: NoMessageValues;
  keyRule: NoMessageValues;
  targetRequired: NoMessageValues;
  atMost: { readonly max: number };
  atLeastOne: NoMessageValues;
  enteredValue: { readonly value: string };
}>({
  add: {
    id: 'common.reasonListEditor.add',
    defaultMessage: 'Add reason',
    description: 'Button under a list of review reasons in the queue settings that adds a reason.',
  },
  remove: {
    id: 'common.reasonListEditor.remove',
    defaultMessage: 'Remove',
    description: 'Button beside a review reason in the queue settings that removes it from the list.',
  },
  removeAria: {
    id: 'common.reasonListEditor.removeAria',
    defaultMessage: 'Remove {label}',
    description: 'Screen-reader name of the Remove button beside a review reason. {label} is the reason as written.',
  },
  label: {
    id: 'common.reasonListEditor.label',
    defaultMessage: 'Reason',
    description: 'Column label of a list of review reasons in the queue settings: the reason as reviewers read it.',
  },
  key: {
    id: 'common.reasonListEditor.key',
    defaultMessage: 'Key',
    description:
      "Column label of a list of review reasons in the queue settings: the reason's stable key, which routing rules test as the review reason. Filled in from the reason; it cannot be changed once saved.",
  },
  target: {
    id: 'common.reasonListEditor.target',
    defaultMessage: 'Target',
    description:
      'Column label of the list of reroute reasons in the queue settings: the queue or named team the reason sends the document to.',
  },
  targetPlaceholder: {
    id: 'common.reasonListEditor.targetPlaceholder',
    defaultMessage: 'A queue, or a team name',
    description: 'Placeholder of the Target field of a reroute reason in the queue settings.',
  },
  empty: {
    id: 'common.reasonListEditor.empty',
    defaultMessage: 'No reasons. None is asked for this result.',
    description: 'Shown in place of a list of review reasons in the queue settings when it has none: reviewers are not asked for one.',
  },
  required: {
    id: 'common.reasonListEditor.required',
    defaultMessage: 'Enter a reason.',
    description: 'Error under an empty review reason in the queue settings.',
  },
  duplicate: {
    id: 'common.reasonListEditor.duplicate',
    defaultMessage: 'This is already in the list.',
    description: 'Error under a review reason, or its key, that the list already has.',
  },
  keyRule: {
    id: 'common.reasonListEditor.keyRule',
    defaultMessage: 'Use lowercase letters, digits and _, starting with a letter or digit (at most 64).',
    description: "Error under a review reason's key that does not follow the key rule.",
  },
  targetRequired: {
    id: 'common.reasonListEditor.targetRequired',
    defaultMessage: 'Enter where this reason sends the document.',
    description: 'Error under the Target field of a reroute reason left empty.',
  },
  atMost: {
    id: 'common.reasonListEditor.atMost',
    defaultMessage: 'Keep it to {max, number} reasons.',
    description: 'Shown under a list of review reasons that is full or too long. {max} is how many reasons a list may have.',
  },
  atLeastOne: {
    id: 'common.reasonListEditor.atLeastOne',
    defaultMessage: 'Enter at least one reason.',
    description: 'Shown under a list of review reasons that must have at least one when it has none.',
  },
  enteredValue: {
    id: 'common.reasonListEditor.enteredValue',
    defaultMessage: 'Use "{value}"',
    description: 'Option of the Target field of a reroute reason that uses the typed text as the target. {value} is that text.',
  },
});

interface RowErrors {
  label?: string;
  key?: string;
  target?: string;
}

interface ListCheck {
  rows: RowErrors[];
  /** About the list as a whole: too many, or none where one is required. */
  list?: string;
}

const checkList = (
  kind: ReasonListKind,
  items: readonly ReasonListItem[],
  { required = false, max = DEFAULT_MAX_REASONS }: { required?: boolean; max?: number },
  intl: Pick<IntlShape, 'formatMessage'>,
): ListCheck => {
  const labels = new Map<string, number>();
  const keys = new Map<string, number>();
  items.forEach((item) => {
    const label = item.label.trim();
    if (label) labels.set(label, (labels.get(label) ?? 0) + 1);
    if (kind !== 'plain') keys.set(item.key, (keys.get(item.key) ?? 0) + 1);
  });
  const rows = items.map((item): RowErrors => {
    const label = item.label.trim();
    const errors: RowErrors = {};
    if (!label) errors.label = intl.formatMessage(messages.required);
    else if (kind === 'plain' && (labels.get(label) ?? 0) > 1) errors.label = intl.formatMessage(messages.duplicate);
    if (kind !== 'plain') {
      if (!REASON_KEY_PATTERN.test(item.key)) errors.key = intl.formatMessage(messages.keyRule);
      else if ((keys.get(item.key) ?? 0) > 1) errors.key = intl.formatMessage(messages.duplicate);
    }
    if (kind === 'keyed-target' && !(item.target ?? '').trim()) errors.target = intl.formatMessage(messages.targetRequired);
    return errors;
  });
  let list: string | undefined;
  if (items.length > max) list = intl.formatMessage(messages.atMost, { max });
  else if (required && items.length === 0) list = intl.formatMessage(messages.atLeastOne);
  return { rows, list };
};

/** Whether a reason list can be saved: the first problem in words, or undefined. */
export const reasonListErrors = (
  kind: ReasonListKind,
  items: readonly ReasonListItem[],
  options: { required?: boolean; max?: number },
  intl: Pick<IntlShape, 'formatMessage'>,
): string | undefined => {
  const check = checkList(kind, items, options, intl);
  return check.list ?? check.rows.flatMap((r) => [r.label, r.key, r.target]).find(Boolean);
};

/** A plain list's texts as editor items. */
export const plainReasonItems = (reasons: readonly string[] | null | undefined): ReasonListItem[] =>
  (reasons ?? []).map((label) => ({ key: label, label, saved: true }));

/** Keyed reasons, as stored, as editor items: their keys are saved. */
export const keyedReasonItems = (
  reasons: readonly { key: string; label: string; target?: string | null }[] | null | undefined,
): ReasonListItem[] => (reasons ?? []).map((r) => ({ key: r.key, label: r.label, target: r.target ?? undefined, saved: true }));

interface ReasonListEditorProps {
  kind: ReasonListKind;
  items: readonly ReasonListItem[];
  onChange: (items: ReasonListItem[]) => void;
  /** The queues a reroute target can name; free text is accepted too. */
  queueOptions?: readonly { id: string; name: string }[];
  max?: number;
  /** The list must have at least one reason. */
  required?: boolean;
  /** Show the row problems (after a save was tried). */
  showErrors?: boolean;
  /** Shown when the list is empty; by default, that no reason is asked. */
  emptyText?: string;
}

const ReasonListEditor = ({
  kind,
  items,
  onChange,
  queueOptions = [],
  max = DEFAULT_MAX_REASONS,
  required = false,
  showErrors = false,
  emptyText,
}: ReasonListEditorProps): React.JSX.Element => {
  const intl = useIntl();
  const check = checkList(kind, items, { required, max }, intl);
  const keyed = kind !== 'plain';

  const update = (index: number, change: Partial<ReasonListItem>) =>
    onChange(items.map((item, i) => (i === index ? { ...item, ...change } : item)));

  const setLabel = (index: number, label: string) => {
    const item = items[index];
    if (!keyed || item.saved || item.keyEdited) {
      update(index, kind === 'plain' ? { label, key: label } : { label });
      return;
    }
    const others = items.filter((_, i) => i !== index).map((i) => i.key);
    update(index, { label, key: uniqueKey(reasonKeyFromLabel(label), others) });
  };

  const add = () =>
    onChange([
      ...items,
      {
        key: keyed
          ? uniqueKey(
              'reason',
              items.map((i) => i.key),
            )
          : '',
        label: '',
        target: '',
      },
    ]);

  const rowError = (index: number, field: keyof RowErrors) => (showErrors ? check.rows[index]?.[field] : undefined);

  const definition = [
    {
      label: intl.formatMessage(messages.label),
      control: (item: ReasonListItem, index: number) => (
        <Input
          value={item.label}
          ariaLabel={`${intl.formatMessage(messages.label)} ${index + 1}`}
          onChange={({ detail }) => setLabel(index, detail.value)}
        />
      ),
      errorText: (_item: ReasonListItem, index: number) => rowError(index, 'label'),
    },
    ...(keyed
      ? [
          {
            label: intl.formatMessage(messages.key),
            control: (item: ReasonListItem, index: number) => (
              <Input
                value={item.key}
                disabled={item.saved}
                ariaLabel={`${intl.formatMessage(messages.key)} ${index + 1}`}
                onChange={({ detail }) => update(index, { key: detail.value, keyEdited: true })}
              />
            ),
            errorText: (_item: ReasonListItem, index: number) => rowError(index, 'key'),
          },
        ]
      : []),
    ...(kind === 'keyed-target'
      ? [
          {
            label: intl.formatMessage(messages.target),
            control: (item: ReasonListItem, index: number) => (
              <Autosuggest
                value={item.target ?? ''}
                options={queueOptions.map((q) => ({ value: q.id, label: q.name, description: q.name === q.id ? undefined : q.id }))}
                enteredTextLabel={(value) => intl.formatMessage(messages.enteredValue, { value })}
                placeholder={intl.formatMessage(messages.targetPlaceholder)}
                ariaLabel={`${intl.formatMessage(messages.target)} ${index + 1}`}
                onChange={({ detail }) => update(index, { target: detail.value })}
              />
            ),
            errorText: (_item: ReasonListItem, index: number) => rowError(index, 'target'),
          },
        ]
      : []),
  ];

  return (
    <>
      <AttributeEditor<ReasonListItem>
        items={items}
        definition={definition}
        addButtonText={intl.formatMessage(messages.add)}
        removeButtonText={intl.formatMessage(messages.remove)}
        removeButtonAriaLabel={(item) => intl.formatMessage(messages.removeAria, { label: item.label || item.key })}
        onAddButtonClick={add}
        onRemoveButtonClick={({ detail }) => onChange(items.filter((_, i) => i !== detail.itemIndex))}
        disableAddButton={items.length >= max}
        additionalInfo={items.length >= max ? intl.formatMessage(messages.atMost, { max }) : undefined}
        empty={emptyText ?? intl.formatMessage(messages.empty)}
      />
      {showErrors && check.list && <Box color="text-status-error">{check.list}</Box>}
    </>
  );
};

export default ReasonListEditor;
