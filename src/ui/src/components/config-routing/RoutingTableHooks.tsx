// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Routing tables in a step's hook list, in Processing Settings. The OCR, Classification
// and Policy rule validation steps list their Lambda hooks and the routing tables that run
// among them, in run order. The Extraction step lists its tables below its Lambda hooks:
// they run once, after the sections, and their order is not read. A table's row opens it in the Routing Rules tab and takes it
// out of the step; Add hook adds a Lambda function, as before, or one of the profile's
// routing tables with an order. Both change the table's `stage`, `order` and `enabled`,
// the fields the Routing Rules tab edits (see routing-tables.ts).
import React, { useEffect, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  ButtonDropdown,
  FormField,
  Input,
  Link,
  Modal,
  Select,
  SpaceBetween,
  type SelectProps,
} from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import { stageMessage } from './RunsAfterSelect';
import { REVIEW_ROUTING_STAGE, usesOrder } from './routing-stages';
import { DEFAULT_TABLE_ORDER, ruleStageProblems, tableEnabled, tableLabel, tableOrder, tablesToAdd } from './routing-tables';
import type { RoutingConfig, RoutingTable } from './routing-types';

const messages = defineMessages<{
  badge: NoMessageValues;
  order: { readonly order: number };
  afterSections: NoMessageValues;
  lambdasPerSection: NoMessageValues;
  rules: { readonly count: number };
  open: NoMessageValues;
  openAria: { readonly label: string };
  remove: NoMessageValues;
  removeAria: { readonly label: string };
  addHook: NoMessageValues;
  addLambda: NoMessageValues;
  addTable: NoMessageValues;
  adminsOnly: NoMessageValues;
  noTableToAdd: NoMessageValues;
  modalHeader: NoMessageValues;
  tableLabel: NoMessageValues;
  tableDescription: NoMessageValues;
  tablePlaceholder: NoMessageValues;
  runsElsewhere: { readonly stage: string };
  runsAtReviewRouting: NoMessageValues;
  leavesBuiltIn: NoMessageValues;
  rulesNotHere: { readonly count: number };
  off: NoMessageValues;
  orderLabel: NoMessageValues;
  orderDescription: NoMessageValues;
  orderInvalid: NoMessageValues;
  cancel: NoMessageValues;
  add: NoMessageValues;
  close: NoMessageValues;
}>({
  badge: {
    id: 'routing.hooks.badge',
    defaultMessage: 'Routing table',
    description: "Badge on a routing table in a step's list of post-step pipeline hooks, beside the Lambda hooks.",
  },
  order: {
    id: 'routing.hooks.order',
    defaultMessage: 'Order {order, number}',
    description: "Where a routing table runs among the step's hooks. {order} is its order: lower runs first.",
  },
  afterSections: {
    id: 'routing.hooks.afterSections',
    defaultMessage: 'Runs once per document, after the sections are extracted.',
    description:
      "Note on a routing table in the Extraction step's hook list, and in the dialog that adds one there: the table runs once, after extraction and assessment of the sections, apart from the step's Lambda hooks.",
  },
  lambdasPerSection: {
    id: 'routing.hooks.lambdasPerSection',
    defaultMessage: 'The Lambda hooks above run per section.',
    description:
      "Second sentence of the note on a routing table in the Extraction step's hook list, shown when the list has Lambda hooks: they run for each section, the table once.",
  },
  rules: {
    id: 'routing.hooks.rules',
    defaultMessage: '{count, plural, one {# routing rule} other {# routing rules}}',
    description: "How many routing rules a routing table in a step's hook list has.",
  },
  open: {
    id: 'routing.hooks.open',
    defaultMessage: 'Open in Routing Rules',
    description: "Link on a routing table in a step's hook list: shows the table in the Routing Rules tab.",
  },
  openAria: {
    id: 'routing.hooks.openAria',
    defaultMessage: 'Open {label} in Routing Rules',
    description: 'Accessible name of the Open in Routing Rules link. {label} is the name of the routing table.',
  },
  remove: {
    id: 'routing.hooks.remove',
    defaultMessage: 'Remove from this step',
    description: "Button on a routing table in a step's hook list: turns the table off. It stays in the Routing Rules tab.",
  },
  removeAria: {
    id: 'routing.hooks.removeAria',
    defaultMessage: 'Remove {label} from this step',
    description: 'Accessible name of the Remove from this step button. {label} is the name of the routing table.',
  },
  addHook: {
    id: 'routing.hooks.addHook',
    defaultMessage: 'Add hook',
    description: "Menu under a step's list of post-step pipeline hooks: adds a Lambda function or a routing table.",
  },
  addLambda: {
    id: 'routing.hooks.addLambda',
    defaultMessage: 'Lambda function',
    description: 'Item of the Add hook menu: adds a Lambda function hook, by its ARN.',
  },
  addTable: {
    id: 'routing.hooks.addTable',
    defaultMessage: 'Routing table',
    description: "Item of the Add hook menu: runs one of the profile's routing tables after this step.",
  },
  adminsOnly: {
    id: 'routing.hooks.adminsOnly',
    defaultMessage: 'Only Admins can change routing tables.',
    description: 'Why the Routing table item of the Add hook menu is disabled, for a user who is not an Admin.',
  },
  noTableToAdd: {
    id: 'routing.hooks.noTableToAdd',
    defaultMessage: 'No other routing table to add. Add one in the Routing Rules tab.',
    description: 'Why the Routing table item of the Add hook menu is disabled: no other table to add.',
  },
  modalHeader: {
    id: 'routing.hooks.modalHeader',
    defaultMessage: 'Add a routing table',
    description: "Title of the dialog that adds one of the profile's routing tables to a step's hook list.",
  },
  tableLabel: {
    id: 'routing.hooks.tableLabel',
    defaultMessage: 'Routing table',
    description: 'Label of the list of routing tables in the dialog that adds one to a step.',
  },
  tableDescription: {
    id: 'routing.hooks.tableDescription',
    defaultMessage: 'Tables are edited in the Routing Rules tab. A table runs at one point.',
    description: 'Help under the list of routing tables in the dialog that adds one to a step.',
  },
  tablePlaceholder: {
    id: 'routing.hooks.tablePlaceholder',
    defaultMessage: 'Choose a table',
    description: 'Placeholder of the list of routing tables in the dialog that adds one to a step.',
  },
  runsElsewhere: {
    id: 'routing.hooks.runsElsewhere',
    defaultMessage: 'This table runs after {stage}. Adding it here moves it.',
    description:
      'Second line of a routing table in the dialog that adds one to a step, for a table that runs after another step. {stage} is that step: OCR, Classification or Policy rule validation.',
  },
  runsAtReviewRouting: {
    id: 'routing.hooks.runsAtReviewRouting',
    defaultMessage: 'This table runs at the Review Routing step. Adding it here moves it.',
    description: 'Second line of a routing table in the dialog that adds one to a step, for the table of the Review Routing step.',
  },
  leavesBuiltIn: {
    id: 'routing.hooks.leavesBuiltIn',
    defaultMessage: 'Moved, it leaves no table at the Review Routing step, which then uses the built-in routing rules.',
    description:
      'Shown in the dialog that adds a routing table to a step when the chosen table is the only one at the Review Routing step: moving it makes that step use the built-in routing rules.',
  },
  rulesNotHere: {
    id: 'routing.hooks.rulesNotHere',
    defaultMessage:
      '{count, plural, one {# routing rule of this table cannot run at this step. Change it in the Routing Rules tab before you save.} other {# routing rules of this table cannot run at this step. Change them in the Routing Rules tab before you save.}}',
    description:
      'Shown in the dialog that adds a routing table to a step when routing rules of the chosen table read an input, or have an outcome, that the step does not have. {count} is how many.',
  },
  off: {
    id: 'routing.hooks.off',
    defaultMessage: 'This table is off. Adding it here turns it on.',
    description: 'Second line of a routing table in the dialog that adds one to a step, for a table that is off.',
  },
  orderLabel: {
    id: 'routing.hooks.orderLabel',
    defaultMessage: 'Order',
    description: "Label of the number that places the routing table among the step's Lambda hooks.",
  },
  orderDescription: {
    id: 'routing.hooks.orderDescription',
    defaultMessage: "Lower runs first, among the step's Lambda hooks.",
    description: 'Help under the Order field of the dialog that adds a routing table to a step.',
  },
  orderInvalid: {
    id: 'routing.hooks.orderInvalid',
    defaultMessage: 'Enter a whole number.',
    description: 'Error under the Order field of the dialog that adds a routing table to a step.',
  },
  cancel: {
    id: 'routing.hooks.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the dialog that adds a routing table to a step, without adding it.',
  },
  add: {
    id: 'routing.hooks.add',
    defaultMessage: 'Add',
    description: 'Button that adds the chosen routing table to the step.',
  },
  close: {
    id: 'routing.hooks.close',
    defaultMessage: 'Close dialog',
    description: 'Accessible name of the close button in the corner of the dialog that adds a routing table to a step.',
  },
});

interface RoutingTableHookRowProps {
  table: RoutingTable;
  /** True when the step's list has Lambda hooks, which after extraction run per section. */
  hasLambdaHooks?: boolean;
  /** Shows the table in the Routing Rules tab. */
  onOpen: () => void;
  /** Takes the table out of this step; none for a user who cannot change routing tables. */
  onRemove?: () => void;
}

/** A routing table in a step's hook list: its order where the step reads it, or that it runs once after the sections. */
export const RoutingTableHookRow = ({ table, hasLambdaHooks = false, onOpen, onRemove }: RoutingTableHookRowProps): React.JSX.Element => {
  const intl = useIntl();
  const label = tableLabel(table);
  const ordered = usesOrder(table.stage);
  return (
    <Box padding={{ vertical: 'xs' }} data-testid="routing-table-hook">
      <SpaceBetween direction="horizontal" size="xs" alignItems="center">
        {ordered && (
          <Box fontSize="body-s" color="text-body-secondary">
            {intl.formatMessage(messages.order, { order: tableOrder(table) })}
          </Box>
        )}
        <Badge color="blue">{intl.formatMessage(messages.badge)}</Badge>
        <Box fontWeight="bold">{label}</Box>
        <Box fontSize="body-s" color="text-body-secondary">
          {intl.formatMessage(messages.rules, { count: table.rules.length })}
        </Box>
        <Link
          ariaLabel={intl.formatMessage(messages.openAria, { label })}
          onFollow={(event) => {
            event.preventDefault();
            onOpen();
          }}
        >
          {intl.formatMessage(messages.open)}
        </Link>
        {onRemove && (
          <Button variant="inline-link" ariaLabel={intl.formatMessage(messages.removeAria, { label })} onClick={onRemove}>
            {intl.formatMessage(messages.remove)}
          </Button>
        )}
      </SpaceBetween>
      {!ordered && (
        <Box fontSize="body-s" color="text-body-secondary">
          {intl.formatMessage(messages.afterSections)}
          {hasLambdaHooks && <> {intl.formatMessage(messages.lambdasPerSection)}</>}
        </Box>
      )}
    </Box>
  );
};

interface AddHookMenuProps {
  /** Adds a Lambda function hook, as the list always has. */
  onAddLambda: () => void;
  onAddTable: () => void;
  routing: RoutingConfig;
  stage: string;
  /** True for a user who cannot change routing tables. */
  readOnly: boolean;
  /** True when the step's hook list is shown read-only, so nothing can be added to it. */
  disabled?: boolean;
}

/** The Add hook menu of a step's hook list: a Lambda function, or a routing table. */
export const AddHookMenu = ({
  onAddLambda,
  onAddTable,
  routing,
  stage,
  readOnly,
  disabled = false,
}: AddHookMenuProps): React.JSX.Element => {
  const intl = useIntl();
  const nothingToAdd = tablesToAdd(routing, stage).length === 0;
  let tableDisabledReason: string | undefined;
  if (readOnly) tableDisabledReason = intl.formatMessage(messages.adminsOnly);
  else if (nothingToAdd) tableDisabledReason = intl.formatMessage(messages.noTableToAdd);
  return (
    <ButtonDropdown
      disabled={disabled}
      items={[
        { id: 'lambda', text: intl.formatMessage(messages.addLambda) },
        { id: 'table', text: intl.formatMessage(messages.addTable), disabled: !!tableDisabledReason, disabledReason: tableDisabledReason },
      ]}
      onItemClick={({ detail }) => {
        if (detail.id === 'lambda') onAddLambda();
        if (detail.id === 'table') onAddTable();
      }}
    >
      {intl.formatMessage(messages.addHook)}
    </ButtonDropdown>
  );
};

interface AddRoutingTableModalProps {
  visible: boolean;
  routing: RoutingConfig;
  /** The hook stage of the step the table is added to. */
  stage: string;
  /** True when the profile uses Blueprint mode, which runs a document again from fewer steps. */
  blueprintMode?: boolean;
  onDismiss: () => void;
  /** Places the table at `index` in `routing.tables` at the stage, with the order where the stage reads it. */
  onAdd: (index: number, order?: number) => void;
}

/**
 * The dialog that adds one of the profile's routing tables to a step, with its order. No
 * table is chosen when it opens, since a choice moves the table from where it runs. The
 * order starts at the chosen table's own, so a table taken out of the step and added back
 * runs where it ran.
 */
export const AddRoutingTableModal = ({
  visible,
  routing,
  stage,
  blueprintMode = false,
  onDismiss,
  onAdd,
}: AddRoutingTableModalProps): React.JSX.Element => {
  const intl = useIntl();
  const candidates = tablesToAdd(routing, stage);
  const [choice, setChoice] = useState<number | null>(null);
  const [order, setOrder] = useState(String(DEFAULT_TABLE_ORDER));
  const [submitted, setSubmitted] = useState(false);

  useEffect(() => {
    if (!visible) return;
    setChoice(null);
    setOrder(String(DEFAULT_TABLE_ORDER));
    setSubmitted(false);
  }, [visible]);

  const choose = (index: number | null): void => {
    setChoice(index);
    const chosen = index === null ? undefined : routing.tables[index];
    if (chosen) setOrder(String(tableOrder(chosen)));
  };

  const stageLabel = (value: string): string => {
    const message = stageMessage(value);
    return message ? intl.formatMessage(message) : value;
  };
  const placedDescription = (table: RoutingTable): string => {
    if (!tableEnabled(table)) return intl.formatMessage(messages.off);
    if (table.stage === REVIEW_ROUTING_STAGE) return intl.formatMessage(messages.runsAtReviewRouting);
    return intl.formatMessage(messages.runsElsewhere, { stage: stageLabel(table.stage) });
  };
  const options: SelectProps.Option[] = candidates.map(({ index, table }) => ({
    value: String(index),
    label: tableLabel(table),
    description: placedDescription(table),
  }));
  const chosenTable = choice === null ? undefined : routing.tables[choice];
  // What moving the chosen table here would leave wrong: its rules at this step, and the Review Routing step without a table.
  const rulesNotHere = chosenTable ? ruleStageProblems(chosenTable.rules, stage, blueprintMode).length : 0;
  const leavesBuiltIn =
    chosenTable?.stage === REVIEW_ROUTING_STAGE &&
    !routing.tables.some((table, index) => index !== choice && table.stage === REVIEW_ROUTING_STAGE);
  const ordered = usesOrder(stage);
  const orderNumber = Number(order);
  const orderValid = !ordered || (order.trim() !== '' && Number.isInteger(orderNumber));

  const add = (): void => {
    setSubmitted(true);
    if (choice === null || !orderValid) return;
    onAdd(choice, ordered ? orderNumber : undefined);
  };

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      closeAriaLabel={intl.formatMessage(messages.close)}
      header={intl.formatMessage(messages.modalHeader)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              {intl.formatMessage(messages.cancel)}
            </Button>
            <Button variant="primary" disabled={choice === null} onClick={add}>
              {intl.formatMessage(messages.add)}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        <FormField label={intl.formatMessage(messages.tableLabel)} description={intl.formatMessage(messages.tableDescription)}>
          <Select
            selectedOption={options.find((option) => option.value === String(choice)) ?? null}
            options={options}
            placeholder={intl.formatMessage(messages.tablePlaceholder)}
            onChange={({ detail }) => choose(detail.selectedOption.value === undefined ? null : Number(detail.selectedOption.value))}
          />
        </FormField>
        {(rulesNotHere > 0 || leavesBuiltIn) && (
          <Alert type="warning">
            <SpaceBetween size="xxs">
              {rulesNotHere > 0 && <span>{intl.formatMessage(messages.rulesNotHere, { count: rulesNotHere })}</span>}
              {leavesBuiltIn && <span>{intl.formatMessage(messages.leavesBuiltIn)}</span>}
            </SpaceBetween>
          </Alert>
        )}
        {ordered ? (
          <FormField
            label={intl.formatMessage(messages.orderLabel)}
            description={intl.formatMessage(messages.orderDescription)}
            errorText={submitted && !orderValid ? intl.formatMessage(messages.orderInvalid) : undefined}
          >
            <Input type="number" inputMode="numeric" value={order} onChange={({ detail }) => setOrder(detail.value)} />
          </FormField>
        ) : (
          <Box color="text-body-secondary">{intl.formatMessage(messages.afterSections)}</Box>
        )}
      </SpaceBetween>
    </Modal>
  );
};

/** What `useHeldOrder` returns: the keys to show, and the focus handlers for the element that holds them. */
export interface HeldOrder {
  shown: string[];
  handlers: Pick<React.DOMAttributes<HTMLElement>, 'onFocus' | 'onBlur'>;
}

/**
 * Keys of a list kept in run order, which an order typed in the list changes. While a
 * field inside the element given `handlers` has the focus, the keys keep the places they
 * had, so an entry whose order is being typed does not move under the cursor; a key
 * that appears meanwhile goes last. The run order is shown again once the field loses
 * the focus.
 */
export const useHeldOrder = (keys: readonly string[]): HeldOrder => {
  const [held, setHeld] = useState<readonly string[] | null>(null);
  const shown = held ? [...held.filter((key) => keys.includes(key)), ...keys.filter((key) => !held.includes(key))] : [...keys];
  const isField = (target: EventTarget): boolean => target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement;
  return {
    shown,
    handlers: {
      onFocus: (event) => {
        if (isField(event.target)) setHeld((current) => current ?? keys);
      },
      onBlur: (event) => {
        if (isField(event.target)) setHeld(null);
      },
    },
  };
};

interface HookRunOrderProps {
  /** The entries in run order, each with a key that follows it. */
  entries: readonly { key: string; content: React.ReactNode }[];
}

/** A step's hook list in run order, held in place while an order is typed (`useHeldOrder`). */
export const HookRunOrder = ({ entries }: HookRunOrderProps): React.JSX.Element => {
  const { shown, handlers } = useHeldOrder(entries.map((entry) => entry.key));
  return (
    <div {...handlers}>
      {shown
        .flatMap((key) => entries.filter((entry) => entry.key === key))
        .map((entry) => (
          <React.Fragment key={entry.key}>{entry.content}</React.Fragment>
        ))}
    </div>
  );
};
