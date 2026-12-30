// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// One routing table of the Routing Rules tab: its header (label, when it runs, its order
// among the step's Lambda hooks, on or off, and its actions), its routing rules in the
// order they are evaluated, its default outcome, and the test on a document. The first
// enabled routing rule whose conditions all hold decides what happens to a document; at
// the Review Routing step that is whether it is reviewed, and in which queue.
//
// The editor changes the profile's `routing` section through `onChange`, and nothing
// else. For anyone but an Admin it shows the table, opens each routing rule read-only and
// offers no action.
import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  ButtonDropdown,
  Container,
  FormField,
  Header,
  Icon,
  Input,
  Link,
  Modal,
  SpaceBetween,
  StatusIndicator,
  Table,
  Toggle,
  type InputProps,
  type TableProps,
} from '@cloudscape-design/components';
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  closestCenter,
  useSensor,
  useSensors,
  type Announcements,
  type DragEndEvent,
  type ScreenReaderInstructions,
} from '@dnd-kit/core';
import { SortableContext, arrayMove, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type MessageTag, type NoMessageValues } from 'react-intl';

import { useEditedProfileHookOnly } from '../../contexts/hook-only-profile';
import type { RoutingTestResult } from '../../graphql/generated/operation-types';
import { reviewManagementHref } from '../../routes/constants';
import { TableEmptyState } from '../common/table';
import { stepMessage } from '../run-plan/StartStepPicker';
import ReasonField, { byteLength } from './ReasonField';
import { conditionText, inputMessage } from './RoutingConditionsEditor';
import RoutingDmnControls, { type RoutingDmnControlsRef } from './RoutingDmnControls';
import RoutingOutcomeEditor, { OutcomeIcon, outcomeKindMessage, type QueueChoice } from './RoutingOutcomeEditor';
import RoutingRuleModal, { type OpenRuleDialog } from './RoutingRuleModal';
import RoutingTestPanel from './RoutingTestPanel';
import RunsAfterSelect, { runsAfterMessage, stageMessage } from './RunsAfterSelect';
import { actionsOf, outcomeKindsFor, outcomeOf, outcomeProblems, sameOutcome, type OutcomeDraft } from './routing-actions';
import { shadowedRules } from './routing-shadowing';
import { REVIEW_ROUTING_STAGE, usesOrder } from './routing-stages';
import {
  ruleStageProblems,
  setTableEnabled,
  setTableOrder,
  setTableStage,
  tableEnabled,
  tableLabel,
  tableOrder,
  withTable,
  type PlacementProblem,
} from './routing-tables';
import {
  BUILT_IN_PREFIX,
  DEFAULT_QUEUE_ID,
  MAX_LABEL_BYTES,
  MAX_PLACEMENTS,
  MAX_REASON_BYTES,
  MAX_RULES,
  MIN_PLACEMENTS,
  RULE_ID_PATTERN,
  isBuiltIn,
  missingBuiltInRules,
  queueOf,
  readsPolicyResult,
  refusedRuleId,
  withRules,
  type RoutingConfig,
  type RoutingRule,
  type RoutingTable,
} from './routing-types';

const messages = defineMessages<{
  counter: { readonly count: number };
  description: NoMessageValues;
  addRule: NoMessageValues;
  moreActions: NoMessageValues;
  importDmn: NoMessageValues;
  exportDmn15: NoMessageValues;
  exportDmn13: NoMessageValues;
  exportDmn13Hint: NoMessageValues;
  restoreBuiltIn: NoMessageValues;
  restoreBuiltInNone: NoMessageValues;
  ruleLimit: { readonly max: number };
  serverErrorHeader: NoMessageValues;
  editNamedRule: { readonly id: string };
  shadowedHeader: NoMessageValues;
  shadowedItem: { readonly rule: string; readonly earlier: string };
  unknownQueueHeader: NoMessageValues;
  unknownQueueItem: { readonly rule: string; readonly queue: string };
  unknownDefaultQueue: { readonly queue: string };
  reorderColumn: NoMessageValues;
  reorderAria: { readonly id: string };
  roleDescription: NoMessageValues;
  positionColumn: NoMessageValues;
  idColumn: NoMessageValues;
  builtIn: NoMessageValues;
  labelColumn: NoMessageValues;
  openAria: { readonly id: string };
  conditionsColumn: NoMessageValues;
  noConditions: NoMessageValues;
  outcomeColumn: NoMessageValues;
  outcomeQueue: { readonly queue: string };
  notReviewed: NoMessageValues;
  enabledColumn: NoMessageValues;
  enabledAria: { readonly id: string };
  actionsColumn: NoMessageValues;
  actionsAria: { readonly id: string };
  edit: NoMessageValues;
  duplicate: NoMessageValues;
  moveUp: NoMessageValues;
  moveDown: NoMessageValues;
  remove: NoMessageValues;
  deleteHeader: { readonly id: string };
  deleteBody: NoMessageValues;
  deleteCancel: NoMessageValues;
  deleteConfirm: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyDescription: NoMessageValues;
  emptyAtReviewRouting: NoMessageValues;
  defaultOutcomeLabel: NoMessageValues;
  defaultOutcomeDescription: NoMessageValues;
  defaultQueueLabel: NoMessageValues;
  placementsLabel: NoMessageValues;
  placementsDescription: NoMessageValues;
  placementsError: { readonly min: number; readonly max: number };
  hookDescription: NoMessageValues;
  orderLabel: NoMessageValues;
  orderInvalid: NoMessageValues;
  tableOn: NoMessageValues;
  tableOff: NoMessageValues;
  tableOnAria: { readonly label: string };
  editLabel: { readonly label: string };
  labelInput: NoMessageValues;
  labelSave: NoMessageValues;
  labelCancel: NoMessageValues;
  deleteTable: NoMessageValues;
  deleteTableLast: NoMessageValues;
  deleteTableHeader: { readonly label: string };
  deleteTableBody: NoMessageValues;
  reviewRoutingTaken: NoMessageValues;
  outcomeRunFrom: { readonly step: string };
  outcomeRunFromProfile: { readonly step: string; readonly profile: string };
  outcomeOverride: { readonly settings: string };
  stageProblemsHeader: NoMessageValues;
  stageProblemsBody: NoMessageValues;
  stageProblemInputs: { readonly rule: string; readonly inputs: string; readonly count: number };
  stageProblemOutcome: { readonly rule: string };
  rowInputsNotHere: { readonly inputs: string; readonly count: number };
  rowOutcomeNotHere: NoMessageValues;
  testOff: NoMessageValues;
  notInBlueprintModeRefused: { readonly stage: string };
  labelTooLong: { readonly max: number };
  closeAria: NoMessageValues;
  moreActionsAria: { readonly label: string };
  addRuleAria: { readonly label: string };
}>({
  counter: {
    id: 'routing.layout.counter',
    defaultMessage: '({count, number})',
    description: 'Counter beside the heading of a routing table. {count} is the number of routing rules in the table.',
  },
  description: {
    id: 'routing.layout.description',
    defaultMessage:
      'After policy rule validation, the first enabled routing rule whose conditions all hold decides whether a document is reviewed and in which queue. Routing rules are evaluated in the order shown.',
    description: 'Text under the heading of the routing table that runs at the Review Routing step.',
  },
  addRule: {
    id: 'routing.layout.addRule',
    defaultMessage: 'Add routing rule',
    description: 'Button that opens the dialog for a new routing rule.',
  },
  moreActions: {
    id: 'routing.layout.moreActions',
    defaultMessage: 'More actions',
    description:
      'Menu beside the Add routing rule button of a routing table: importing and exporting the table as DMN, restoring the built-in routing rules, deleting the table.',
  },
  importDmn: {
    id: 'routing.layout.importDmn',
    defaultMessage: 'Import DMN',
    description: 'Menu item that opens a file picker to read a routing table from a DMN file.',
  },
  exportDmn15: {
    id: 'routing.layout.exportDmn15',
    defaultMessage: 'Export DMN 1.5',
    description: 'Menu item that downloads the routing table as a DMN version 1.5 file.',
  },
  exportDmn13: {
    id: 'routing.layout.exportDmn13',
    defaultMessage: 'Export DMN 1.3',
    description: 'Menu item that downloads the routing table as a DMN version 1.3 file.',
  },
  exportDmn13Hint: {
    id: 'routing.layout.exportDmn13Hint',
    defaultMessage: 'The version Camunda Modeler opens',
    description: 'Second line of the Export DMN 1.3 menu item: why this older version is offered.',
  },
  restoreBuiltIn: {
    id: 'routing.layout.restoreBuiltIn',
    defaultMessage: 'Restore built-in routing rules',
    description: 'Menu item, and button of an empty table, that adds the built-in routing rules the table no longer has, at the end.',
  },
  restoreBuiltInNone: {
    id: 'routing.layout.restoreBuiltInNone',
    defaultMessage: 'The table has every built-in routing rule.',
    description: 'Why the Restore built-in routing rules menu item is disabled.',
  },
  ruleLimit: {
    id: 'routing.layout.ruleLimit',
    defaultMessage: 'A table has at most {max, number} routing rules.',
    description: 'Why a routing rule cannot be added or duplicated. {max} is the largest number of routing rules.',
  },
  serverErrorHeader: {
    id: 'routing.layout.serverErrorHeader',
    defaultMessage: 'The configuration was not saved: the routing table was refused',
    description: 'Heading of the error on the Routing Rules tab when the server refused the configuration because of its routing table.',
  },
  editNamedRule: {
    id: 'routing.layout.editNamedRule',
    defaultMessage: 'Edit routing rule {id}',
    description:
      'Button in the error on the Routing Rules tab that opens the routing rule the server named. {id} is the id of the routing rule.',
  },
  shadowedHeader: {
    id: 'routing.layout.shadowedHeader',
    defaultMessage: 'Routing rules that can never match',
    description: 'Heading of the warning that lists routing rules an earlier routing rule always wins over.',
  },
  shadowedItem: {
    id: 'routing.layout.shadowedItem',
    defaultMessage: '{rule} never matches: every document it would match is taken by {earlier}, which comes first.',
    description: 'One line of the warning about unreachable routing rules. {rule} and {earlier} are rule ids.',
  },
  unknownQueueHeader: {
    id: 'routing.layout.unknownQueueHeader',
    defaultMessage: 'Queues that do not exist',
    description: 'Heading of the warning that lists routing rules whose review queue is not in the queue list.',
  },
  unknownQueueItem: {
    id: 'routing.layout.unknownQueueItem',
    defaultMessage:
      '{rule} sends documents to {queue}, which is not a review queue. Create the queue in Review Management, or choose another.',
    description: 'One line of the warning about missing queues. {rule} is a rule id and {queue} a queue id.',
  },
  unknownDefaultQueue: {
    id: 'routing.layout.unknownDefaultQueue',
    defaultMessage: 'The default outcome sends documents to {queue}, which is not a review queue.',
    description: 'Line of the warning about missing queues for the default outcome of the table. {queue} is a queue id.',
  },
  reorderColumn: {
    id: 'routing.layout.reorderColumn',
    defaultMessage: 'Reorder',
    description: 'Accessible header of the column of drag handles that reorder routing rules.',
  },
  roleDescription: {
    id: 'routing.layout.roleDescription',
    defaultMessage: 'sortable routing rule',
    description:
      "What a screen reader calls the drag handle of a routing rule on the Routing Rules tab (its role description), said with the handle's label. Lowercase, like a role name.",
  },
  reorderAria: {
    id: 'routing.layout.reorderAria',
    defaultMessage: 'Reorder routing rule {id}. Press space to pick it up, the arrow keys to move it and space to drop it.',
    description: 'Accessible name of the drag handle of a routing rule. {id} is the id of the rule.',
  },
  positionColumn: {
    id: 'routing.layout.positionColumn',
    defaultMessage: 'Order',
    description: 'Column header: the position of a routing rule in the evaluation order.',
  },
  idColumn: { id: 'routing.layout.idColumn', defaultMessage: 'Id', description: 'Column header: the id of a routing rule.' },
  builtIn: {
    id: 'routing.layout.builtIn',
    defaultMessage: 'Built-in',
    description: 'Badge on a routing rule that ships with the product.',
  },
  labelColumn: { id: 'routing.layout.labelColumn', defaultMessage: 'Label', description: 'Column header: the name of a routing rule.' },
  openAria: {
    id: 'routing.layout.openAria',
    defaultMessage: 'Routing rule {id}',
    description:
      'Accessible name of the link that opens a routing rule that has no label, where the link shows a dash. {id} is the id of the routing rule.',
  },
  conditionsColumn: {
    id: 'routing.layout.conditionsColumn',
    defaultMessage: 'Conditions',
    description: 'Column header: the conditions of a routing rule.',
  },
  noConditions: {
    id: 'routing.layout.noConditions',
    defaultMessage: 'Every document',
    description: 'Shown in the conditions column for a routing rule with no conditions.',
  },
  outcomeColumn: {
    id: 'routing.layout.outcomeColumn',
    defaultMessage: 'Outcome',
    description: 'Column header: what a routing rule does with a document it matches.',
  },
  outcomeQueue: {
    id: 'routing.layout.outcomeQueue',
    defaultMessage: 'Review queue: {queue}',
    description: 'Outcome of a routing rule in the table: the review queue a matching document goes to. {queue} is the name of the queue.',
  },
  notReviewed: {
    id: 'routing.layout.notReviewed',
    defaultMessage: 'Not reviewed',
    description: 'Outcome of a routing rule in the table: a matching document is not reviewed.',
  },
  enabledColumn: {
    id: 'routing.layout.enabledColumn',
    defaultMessage: 'Enabled',
    description: 'Column header: whether a routing rule is switched on.',
  },
  enabledAria: {
    id: 'routing.layout.enabledAria',
    defaultMessage: 'Routing rule {id} enabled',
    description: 'Accessible name of the switch that turns a routing rule on or off. {id} is the id of the rule.',
  },
  actionsColumn: {
    id: 'routing.layout.actionsColumn',
    defaultMessage: 'Actions',
    description: 'Column header: the actions on a routing rule.',
  },
  actionsAria: {
    id: 'routing.layout.actionsAria',
    defaultMessage: 'Actions for routing rule {id}',
    description: 'Accessible name of the menu of actions on a routing rule. {id} is the id of the rule.',
  },
  edit: { id: 'routing.layout.edit', defaultMessage: 'Edit', description: 'Menu item that opens a routing rule in its dialog.' },
  duplicate: {
    id: 'routing.layout.duplicate',
    defaultMessage: 'Duplicate',
    description: 'Menu item that adds a copy of a routing rule, under a new id, right after it.',
  },
  moveUp: {
    id: 'routing.layout.moveUp',
    defaultMessage: 'Move up',
    description: 'Menu item that moves a routing rule one place earlier in the order.',
  },
  moveDown: {
    id: 'routing.layout.moveDown',
    defaultMessage: 'Move down',
    description: 'Menu item that moves a routing rule one place later in the order.',
  },
  remove: {
    id: 'routing.layout.remove',
    defaultMessage: 'Delete',
    description: 'Menu item that removes a routing rule from the table, after a confirmation.',
  },
  deleteHeader: {
    id: 'routing.layout.deleteHeader',
    defaultMessage: 'Delete routing rule {id}?',
    description: 'Title of the dialog that confirms deleting a routing rule. {id} is the id of the routing rule.',
  },
  deleteBody: {
    id: 'routing.layout.deleteBody',
    defaultMessage: 'The routing rule is removed from the table. Nothing is saved until you save the configuration.',
    description: 'Text of the dialog that confirms deleting a routing rule.',
  },
  deleteCancel: {
    id: 'routing.layout.deleteCancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the confirmation of deleting a routing rule and keeps the routing rule.',
  },
  deleteConfirm: {
    id: 'routing.layout.deleteConfirm',
    defaultMessage: 'Delete',
    description: 'Button that confirms deleting a routing rule.',
  },
  emptyTitle: {
    id: 'routing.layout.emptyTitle',
    defaultMessage: 'No routing rules',
    description: 'Title shown in the routing table when it has no routing rule.',
  },
  emptyDescription: {
    id: 'routing.layout.emptyDescription',
    defaultMessage: 'Every document gets the default outcome.',
    description: 'Text shown in the routing table when it has no routing rule.',
  },
  emptyAtReviewRouting: {
    id: 'routing.layout.emptyAtReviewRouting',
    defaultMessage: 'Every document gets the default outcome. This table replaces the built-in routing rules, so they do not run.',
    description:
      'Text shown in the routing table of the Review Routing step when it has no routing rule. A button under it restores the built-in routing rules.',
  },
  defaultOutcomeLabel: {
    id: 'routing.layout.defaultOutcomeLabel',
    defaultMessage: 'Default outcome',
    description: 'Label of the choice of what happens to a document no routing rule matches.',
  },
  defaultOutcomeDescription: {
    id: 'routing.layout.defaultOutcomeDescription',
    defaultMessage: 'What happens to a document that no routing rule matches.',
    description: 'Help under the label of the default outcome of the routing table.',
  },
  defaultQueueLabel: {
    id: 'routing.layout.defaultQueueLabel',
    defaultMessage: 'Queue for the default outcome',
    description: 'Label of the list of review queues for the default outcome of the routing table.',
  },
  placementsLabel: {
    id: 'routing.layout.placementsLabel',
    defaultMessage: 'Maximum placements in a row',
    description: 'Label of the field that limits how many times in a row a document can be placed in a review queue.',
  },
  placementsDescription: {
    id: 'routing.layout.placementsDescription',
    defaultMessage:
      'How many times in a row a document can be placed in a review queue: the first time, and each time a routing rule sends a reviewed document to a queue again. Above it, processing continues without another review.',
    description: 'Help under the field that limits consecutive placements in a review queue.',
  },
  placementsError: {
    id: 'routing.layout.placementsError',
    defaultMessage: 'Enter a whole number from {min, number} to {max, number}.',
    description: 'Error under the field that limits consecutive placements. {min} and {max} are the smallest and largest values allowed.',
  },
  hookDescription: {
    id: 'routing.table.hookDescription',
    defaultMessage:
      'The first enabled routing rule whose conditions hold decides what happens to the document. Routing rules are evaluated in the order shown.',
    description: 'Text under the heading of a routing table that runs after OCR, classification or policy rule validation.',
  },
  orderLabel: {
    id: 'routing.table.orderLabel',
    defaultMessage: 'Order',
    description: "Label of the number that places a routing table among the step's Lambda hooks. Lower runs first.",
  },
  orderInvalid: {
    id: 'routing.table.orderInvalid',
    defaultMessage: 'Enter a whole number. Lower runs first.',
    description: 'Shown under the heading of a routing table when its order is not a whole number.',
  },
  tableOn: {
    id: 'routing.table.on',
    defaultMessage: 'On',
    description: 'Text beside the switch of a routing table that is on: it is evaluated.',
  },
  tableOff: {
    id: 'routing.table.off',
    defaultMessage: 'Off',
    description: 'Text beside the switch of a routing table that is off: it is kept and not evaluated.',
  },
  tableOnAria: {
    id: 'routing.table.onAria',
    defaultMessage: 'Routing table {label} on',
    description: 'Accessible name of the switch that turns a routing table on or off. {label} is the name of the table.',
  },
  editLabel: {
    id: 'routing.table.editLabel',
    defaultMessage: 'Edit the label of {label}',
    description: 'Accessible name of the button beside the heading of a routing table that edits its label. {label} is the current label.',
  },
  labelInput: {
    id: 'routing.table.labelInput',
    defaultMessage: 'Table label',
    description: 'Accessible name of the field that edits the label of a routing table. Left empty, the table shows its id.',
  },
  labelSave: {
    id: 'routing.table.labelSave',
    defaultMessage: 'Save',
    description: 'Button beside the label field of a routing table that keeps the label.',
  },
  labelCancel: {
    id: 'routing.table.labelCancel',
    defaultMessage: 'Cancel',
    description: 'Button beside the label field of a routing table that leaves the label as it was.',
  },
  deleteTable: {
    id: 'routing.table.delete',
    defaultMessage: 'Delete table',
    description: 'Menu item that removes a routing table and its routing rules, after a confirmation.',
  },
  deleteTableLast: {
    id: 'routing.table.deleteLast',
    defaultMessage: 'A profile keeps at least one routing table.',
    description: 'Why the Delete table menu item is disabled: the table is the only one.',
  },
  deleteTableHeader: {
    id: 'routing.table.deleteHeader',
    defaultMessage: 'Delete routing table {label}?',
    description: 'Title of the dialog that confirms deleting a routing table. {label} is the name of the table.',
  },
  deleteTableBody: {
    id: 'routing.table.deleteBody',
    defaultMessage: 'The table and its routing rules are removed. Nothing is saved until you save the configuration.',
    description: 'Text of the dialog that confirms deleting a routing table.',
  },
  reviewRoutingTaken: {
    id: 'routing.table.reviewRoutingTaken',
    defaultMessage:
      'The Review Routing step runs one table, and another table already runs there. Turn this table off, or choose another step.',
    description: 'Warning on a routing table that is on at the Review Routing step when an earlier table is on there too.',
  },
  outcomeRunFrom: {
    id: 'routing.table.outcomeRunFrom',
    defaultMessage: 'Run again from {step}',
    description: 'Outcome of a routing rule in the table: the document runs again from a step. {step} is the name of the step.',
  },
  outcomeRunFromProfile: {
    id: 'routing.table.outcomeRunFromProfile',
    defaultMessage: 'Run again from {step} under {profile}',
    description:
      'Outcome of a routing rule in the table: the document runs again from a step under another profile. {step} is the name of the step, {profile} the name of the profile.',
  },
  outcomeOverride: {
    id: 'routing.table.outcomeOverride',
    defaultMessage: 'Override {settings}',
    description:
      'Outcome of a routing rule in the table, or a second line of a Run again outcome: the settings it changes. {settings} is the list of their keys.',
  },
  stageProblemsHeader: {
    id: 'routing.table.stageProblemsHeader',
    defaultMessage: 'Routing rules that cannot run at this step',
    description:
      'Heading of the warning on a routing table whose routing rules read an input, or have an outcome, that the step the table runs at does not have. Shown after the table is moved to another step.',
  },
  stageProblemsBody: {
    id: 'routing.table.stageProblemsBody',
    defaultMessage: 'The configuration cannot be saved until these routing rules are changed, or the table runs at another step.',
    description: 'Text of the warning about routing rules that cannot run at the step the table runs at.',
  },
  stageProblemInputs: {
    id: 'routing.table.stageProblemInputs',
    defaultMessage: '{rule} reads {inputs}, which {count, plural, one {has} other {have}} no value at this step.',
    description:
      'One line of the warning about routing rules that cannot run at this step. {rule} is a rule id, {inputs} the list of the names of the inputs it reads that have no value there, {count} how many there are.',
  },
  stageProblemOutcome: {
    id: 'routing.table.stageProblemOutcome',
    defaultMessage: '{rule} has an outcome that a table at this step cannot take.',
    description:
      'One line of the warning about routing rules that cannot run at this step: the outcome is not offered there, for example a review queue after OCR. {rule} is a rule id.',
  },
  rowInputsNotHere: {
    id: 'routing.table.rowInputsNotHere',
    defaultMessage: 'No value at this step: {inputs}',
    description:
      'Warning under the conditions of a routing rule that reads inputs the step its table runs at does not have. {inputs} is the list of their names, {count} how many there are.',
  },
  rowOutcomeNotHere: {
    id: 'routing.table.rowOutcomeNotHere',
    defaultMessage: 'Not available at this step',
    description: 'Warning under the outcome of a routing rule that a table at the step it runs at cannot take.',
  },
  testOff: {
    id: 'routing.table.testOff',
    defaultMessage: 'This table is off. The test runs it as if it were on.',
    description: 'Note in the Test on a document section of a routing table that is switched off.',
  },
  notInBlueprintModeRefused: {
    id: 'routing.table.notInBlueprintModeRefused',
    defaultMessage:
      'This profile uses Blueprint mode, which does not reach {stage}. The configuration cannot be saved while a table runs there, on or off. Choose Policy rule validation or the Review Routing step.',
    description:
      'Warning on a routing table, on or off, set to run at a point Blueprint mode does not have: the server refuses the configuration. {stage} is the name of the point: OCR, Classification or Extraction (after all sections).',
  },
  labelTooLong: {
    id: 'routing.table.labelTooLong',
    defaultMessage: 'Use at most {max, number} bytes.',
    description: 'Error under the label field of a routing table when the label is longer than the server takes. {max} is the limit.',
  },
  closeAria: {
    id: 'routing.table.closeAria',
    defaultMessage: 'Close dialog',
    description:
      'Accessible name of the close button in the corner of the dialogs that confirm deleting a routing rule or a routing table.',
  },
  moreActionsAria: {
    id: 'routing.table.moreActionsAria',
    defaultMessage: 'More actions for {label}',
    description: 'Accessible name of the More actions menu of a routing table. {label} is the name of the table.',
  },
  addRuleAria: {
    id: 'routing.table.addRuleAria',
    defaultMessage: 'Add routing rule to {label}',
    description: 'Accessible name of the Add routing rule button of a routing table. {label} is the name of the table.',
  },
});
/** What the table says when its routing rules are not evaluated, or read something that is off. */
const warningMessages = defineMessages<{
  reviewRoutingOff: NoMessageValues;
  openProcessingSettings: NoMessageValues;
  defaultQueueOff: { readonly link: MessageTag };
  policyOff: NoMessageValues;
}>({
  reviewRoutingOff: {
    id: 'routing.warnings.reviewRoutingOff',
    defaultMessage: 'Review Routing is off for this profile, so no document is held for review and these routing rules are not evaluated.',
    description: 'Warning on the Routing Rules tab of a profile whose Review Routing switch (in Processing Settings) is off.',
  },
  openProcessingSettings: {
    id: 'routing.warnings.openProcessingSettings',
    defaultMessage: 'Open Processing Settings',
    description: 'Button in the warning that Review Routing is off: shows the Processing Settings tab, where the switch is.',
  },
  defaultQueueOff: {
    id: 'routing.warnings.defaultQueueOff',
    defaultMessage:
      'The Default review queue is off, so routing rules are not evaluated and documents use the document-page review flow. Turn it on in <link>Review Management</link>.',
    description:
      'Warning on the Routing Rules tab, for an Admin, when the Default review queue is disabled. <link> marks the name of the page where queues are managed.',
  },
  policyOff: {
    id: 'routing.warnings.policyOff',
    defaultMessage: 'Tests a policy rule result; policy rule validation is off',
    description:
      'Warning on a routing rule whose condition or reason reads a policy rule result, in a profile where policy rule validation is off or has no policies.',
  },
});

/**
 * What a screen reader says while a routing rule is dragged by keyboard (dnd-kit's `accessibility`
 * option). `{id}` is the routing rule's id, shown as it is; `{position}` is its place in the evaluation
 * order, counted from 1, out of `{total}` rules.
 */
const dragMessages = defineMessages<{
  instructions: NoMessageValues;
  start: { readonly id: string; readonly position: number; readonly total: number };
  over: { readonly id: string; readonly position: number; readonly total: number };
  overSelf: { readonly id: string; readonly position: number; readonly total: number };
  overNothing: { readonly id: string };
  endMoved: { readonly id: string; readonly position: number; readonly total: number };
  endUnmoved: { readonly id: string; readonly position: number; readonly total: number };
  endNothing: { readonly id: string; readonly position: number; readonly total: number };
  cancel: { readonly id: string; readonly position: number; readonly total: number };
}>({
  instructions: {
    id: 'routing.layout.dragInstructions',
    defaultMessage:
      "To pick up a routing rule, press the space bar or Enter. While you hold it, press the up and down arrow keys to move it, then press the space bar or Enter to drop it, or Escape to cancel. Each rule's menu also has Move up and Move down.",
    description:
      "Hidden instructions a screen reader reads on a routing rule's drag handle on the Routing Rules tab, where the rules are reordered. Move up and Move down are the names of two items of the rule's menu.",
  },
  start: {
    id: 'routing.layout.dragStart',
    defaultMessage: 'Picked up routing rule {id}, at position {position} of {total}.',
    description:
      "Announced by a screen reader when a routing rule is picked up on the Routing Rules tab. {id} is the rule's id, shown as it is; {position} is its place in the evaluation order, counted from 1; {total} is how many rules there are.",
  },
  over: {
    id: 'routing.layout.dragOver',
    defaultMessage: 'Routing rule {id} is over position {position} of {total}. Dropping it here moves it to that position.',
    description:
      "Announced by a screen reader while a dragged routing rule is over a place in the list on the Routing Rules tab. {id} is the dragged rule's id, shown as it is; {position} is the place it is over, counted from 1; {total} is how many rules there are.",
  },
  overSelf: {
    id: 'routing.layout.dragOverSelf',
    defaultMessage: 'Routing rule {id} is over its own place, position {position} of {total}. Dropping it here moves nothing.',
    description:
      "Announced by a screen reader while a dragged routing rule is back over its own place in the list on the Routing Rules tab. {id} is the dragged rule's id, shown as it is; {position} is its place in the evaluation order, counted from 1; {total} is how many rules there are.",
  },
  overNothing: {
    id: 'routing.layout.dragOverNothing',
    defaultMessage: 'Routing rule {id} is not over a place where it can be dropped.',
    description:
      "Announced by a screen reader while a dragged routing rule is not over the list on the Routing Rules tab. {id} is the dragged rule's id, shown as it is.",
  },
  endMoved: {
    id: 'routing.layout.dragEndMoved',
    defaultMessage: 'Dropped routing rule {id}. It is now at position {position} of {total}.',
    description:
      "Announced by a screen reader when a routing rule is dropped in a new place on the Routing Rules tab. {id} is the rule's id, shown as it is; {position} is its new place in the evaluation order, counted from 1; {total} is how many rules there are.",
  },
  endUnmoved: {
    id: 'routing.layout.dragEndUnmoved',
    defaultMessage: 'Dropped routing rule {id} where it was, at position {position} of {total}. Nothing moved.',
    description:
      "Announced by a screen reader when a routing rule is dropped on its own place on the Routing Rules tab. {id} is the rule's id, shown as it is; {position} is its place in the evaluation order, counted from 1; {total} is how many rules there are.",
  },
  endNothing: {
    id: 'routing.layout.dragEndNothing',
    defaultMessage: 'Dropped routing rule {id} outside the list. It stays at position {position} of {total}.',
    description:
      "Announced by a screen reader when a routing rule is dropped where it cannot land on the Routing Rules tab. {id} is the rule's id, shown as it is; {position} is its place in the evaluation order, counted from 1; {total} is how many rules there are.",
  },
  cancel: {
    id: 'routing.layout.dragCancel',
    defaultMessage: 'Moving routing rule {id} was cancelled. It stays at position {position} of {total}.',
    description:
      "Announced by a screen reader when dragging a routing rule is cancelled with Escape on the Routing Rules tab. {id} is the rule's id, shown as it is; {position} is its place in the evaluation order, counted from 1; {total} is how many rules there are.",
  },
});

/** The handle a routing rule is dragged by; also the element the keyboard sensor listens on. */
const DragHandle = ({ sortableId, label }: { sortableId: string; label: string }): React.JSX.Element => {
  const intl = useIntl();
  // dnd-kit's own role description is the English 'sortable'.
  const { attributes, listeners, setNodeRef, transform, transition } = useSortable({
    id: sortableId,
    attributes: { roleDescription: intl.formatMessage(messages.roleDescription) },
  });
  return (
    <span
      ref={setNodeRef}
      style={{ cursor: 'grab', display: 'inline-flex', transform: CSS.Transform.toString(transform), transition }}
      {...attributes}
      {...listeners}
      aria-label={label}
    >
      <Icon name="drag-indicator" />
    </span>
  );
};

/**
 * The routing rules table's screen-reader text for dnd-kit (`DndContext`'s `accessibility`): the
 * instructions and the announcements, worded with `intl`. A drag names its rule by the rule's id,
 * as the handle's label does, and a place by its position in `rows`, counted from 1.
 */
export const routingRulesDragAccessibility = (
  intl: Pick<IntlShape, 'formatMessage'>,
  rows: readonly { readonly key: string; readonly rule: Pick<RoutingRule, 'id'> }[],
): { announcements: Announcements; screenReaderInstructions: ScreenReaderInstructions } => {
  const total = rows.length;
  const rowOf = (key: string | number) => {
    const index = rows.findIndex((row) => row.key === key);
    return { id: index >= 0 ? rows[index].rule.id : String(key), position: index + 1, total };
  };
  return {
    screenReaderInstructions: { draggable: intl.formatMessage(dragMessages.instructions) },
    announcements: {
      onDragStart: ({ active }) => intl.formatMessage(dragMessages.start, rowOf(active.id)),
      onDragOver: ({ active, over }) => {
        if (!over) return intl.formatMessage(dragMessages.overNothing, { id: rowOf(active.id).id });
        if (active.id === over.id) return intl.formatMessage(dragMessages.overSelf, rowOf(active.id));
        return intl.formatMessage(dragMessages.over, { id: rowOf(active.id).id, position: rowOf(over.id).position, total });
      },
      onDragEnd: ({ active, over }) => {
        if (!over) return intl.formatMessage(dragMessages.endNothing, rowOf(active.id));
        if (active.id === over.id) return intl.formatMessage(dragMessages.endUnmoved, rowOf(active.id));
        return intl.formatMessage(dragMessages.endMoved, { id: rowOf(active.id).id, position: rowOf(over.id).position, total });
      },
      onDragCancel: ({ active }) => intl.formatMessage(dragMessages.cancel, rowOf(active.id)),
    },
  };
};

/** The table's default outcome, edited in place: a draft is kept while it is typed, and stored as actions. */
const DefaultOutcome = ({
  table,
  onChange,
  queues,
  profiles,
  currentProfile,
  blueprintMode,
  readOnly,
}: {
  table: RoutingTable;
  onChange: (outcome: RoutingTable['default_outcome']) => void;
  queues: readonly QueueChoice[];
  profiles: readonly string[];
  currentProfile?: string;
  blueprintMode: boolean;
  readOnly: boolean;
}): React.JSX.Element => {
  const intl = useIntl();
  const hookOnly = useEditedProfileHookOnly();
  const stored = table.default_outcome.actions;
  const [draft, setDraft] = useState<OutcomeDraft>(() => outcomeOf(stored));
  // A change from outside (an import, another table's edit of the section) is read again;
  // the draft's own changes are not, so a value being typed stays as typed.
  useEffect(() => {
    if (JSON.stringify(actionsOf(draft)) !== JSON.stringify(stored) && !sameOutcome(draft, outcomeOf(stored))) setDraft(outcomeOf(stored));
  }, [stored]);

  const kinds = outcomeKindsFor(table.stage);
  // No action comes first for a default outcome: it is what most tables want.
  const ordered = ['no_review' as const, ...kinds.filter((kind) => kind !== 'no_review')];
  const change = (next: OutcomeDraft): void => {
    setDraft(next);
    onChange(
      next.kind === 'queue'
        ? { ...table.default_outcome, actions: actionsOf({ ...next, queue: next.queue || DEFAULT_QUEUE_ID }) }
        : // A reason is for a reviewer: an outcome with no queue has none.
          { actions: actionsOf(next), reason: '' },
    );
  };
  const shown = draft.kind === 'queue' ? { ...draft, queue: draft.queue || queueOf(stored) || DEFAULT_QUEUE_ID } : draft;

  return (
    <SpaceBetween size="m">
      <RoutingOutcomeEditor
        value={shown}
        onChange={change}
        kinds={ordered}
        stage={table.stage}
        blueprintMode={blueprintMode}
        problems={outcomeProblems(shown, table.stage, blueprintMode, { hookOnly, name: currentProfile })}
        showProblems
        label={intl.formatMessage(messages.defaultOutcomeLabel)}
        description={intl.formatMessage(messages.defaultOutcomeDescription)}
        queueLabel={intl.formatMessage(messages.defaultQueueLabel)}
        kindDescriptions={false}
        queues={queues}
        profiles={profiles}
        currentProfile={currentProfile}
        readOnly={readOnly}
      />
      {shown.kind === 'queue' && (
        <ReasonField
          value={table.default_outcome.reason}
          onChange={(reason) => onChange({ ...table.default_outcome, reason })}
          readOnly={readOnly}
          conditions={[]}
          maxBytes={MAX_REASON_BYTES}
        />
      )}
    </SpaceBetween>
  );
};

interface RoutingTableEditorProps {
  /** The profile's routing section, as read. */
  routing: RoutingConfig;
  /** The position of this table in `routing.tables`. */
  index: number;
  onChange: (routing: RoutingConfig) => void;
  onDelete: () => void;
  /** True for anyone but an Admin. */
  readOnly: boolean;
  /** True when Review Routing is on for the profile (`hitl.enabled` in the form). */
  reviewRoutingEnabled: boolean;
  /** True when the Default review queue is off. Known to an Admin only. */
  defaultQueueOff: boolean;
  /** True when policy rule validation runs for the profile: it is on and the profile has policies. */
  policyRuleValidationEnabled: boolean;
  /** Shows the Processing Settings tab, where the Review Routing switch is. */
  onOpenProcessingSettings: () => void;
  /** The review queues, for an Admin; null while they are not known. */
  queues: readonly QueueChoice[] | null;
  classes: unknown;
  policyClasses: unknown;
  /** The `routing` section of the system defaults, which holds the built-in routing rules. */
  defaults: unknown;
  /** The profile being edited; it names an exported DMN file. */
  profileName: string;
  /** The configuration profiles a document can run again under. */
  profiles: readonly string[];
  /** What the server refused about this table on the last save, as it said it. */
  serverError: string | null;
  /** What is wrong with where the table runs. */
  problems: readonly PlacementProblem[];
  /** True when the profile uses Blueprint mode, which runs a document again from fewer steps. */
  blueprintMode?: boolean;
  /** Show the limit of consecutive placements: on the table of the Review Routing step. */
  showPlacements: boolean;
  /** False for the only table of the profile. */
  canDelete: boolean;
  /** A routing rule of this table to open in its dialog: the Workflow tab asks for one. */
  openRule?: { tableId: string; ruleId: string } | null;
  /** Called once `openRule` has been handled, so the same rule can be asked for again. */
  onRuleOpened?: () => void;
  /** The routing rule dialog open in any table of the tab (see RoutingRuleModal). */
  openDialog?: React.MutableRefObject<OpenRuleDialog | null>;
  /** False while another tab of the page is shown: the table's dialogs hide with its tab. */
  tabShown?: boolean;
}

interface Row {
  key: string;
  index: number;
  rule: RoutingRule;
}

const RoutingTableEditor = ({
  routing,
  index: tableIndex,
  onChange,
  onDelete,
  readOnly,
  reviewRoutingEnabled,
  defaultQueueOff,
  policyRuleValidationEnabled,
  onOpenProcessingSettings,
  queues,
  classes,
  policyClasses,
  defaults,
  profileName,
  profiles,
  serverError,
  problems,
  blueprintMode = false,
  showPlacements,
  canDelete,
  openRule = null,
  onRuleOpened,
  openDialog,
  tabShown = true,
}: RoutingTableEditorProps): React.JSX.Element => {
  const intl = useIntl();
  const table = routing.tables[tableIndex];
  const { rules } = table;
  const atReviewRouting = table.stage === REVIEW_ROUTING_STAGE;
  const label = tableLabel(table);

  const [editing, setEditing] = useState<{ index: number | null; serverError: string | null } | null>(null);
  // Open the routing rule the Workflow tab asked for. A dialog can be open already, kept
  // with its changes while its tab was hidden: for the same routing rule it shows again;
  // for another it closes first, once the user agrees to discard the changes.
  useEffect(() => {
    if (!openRule) return;
    const index = rules.findIndex((rule) => rule.id === openRule.ruleId);
    const open = openDialog?.current;
    const isOpen = open?.tableId === table.id && open.ruleId === openRule.ruleId;
    if (index >= 0 && !isOpen && (!open || open.confirmDiscard())) {
      open?.close();
      setEditing({ index, serverError: null });
    }
    onRuleOpened?.();
  }, [openRule]);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [deletingTable, setDeletingTable] = useState(false);
  // The label being edited; null while it is shown.
  const [labelDraft, setLabelDraft] = useState<string | null>(null);
  const labelInput = useRef<InputProps.Ref>(null);
  // What the test panel last answered; the routing rule dialog is given it.
  const [lastTest, setLastTest] = useState<RoutingTestResult | null>(null);
  const dmn = useRef<RoutingDmnControlsRef>(null);
  const [dmnBusy, setDmnBusy] = useState(false);
  const [placements, setPlacements] = useState(String(routing.max_consecutive_placements));
  const [order, setOrder] = useState(String(tableOrder(table)));

  const sensors = useSensors(useSensor(PointerSensor), useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }));

  useEffect(() => setPlacements(String(routing.max_consecutive_placements)), [routing.max_consecutive_placements]);
  // A confirmation is about what the tab shows, so it is cancelled when another tab is shown.
  useEffect(() => {
    if (tabShown) return;
    setDeleting(null);
    setDeletingTable(false);
  }, [tabShown]);
  useEffect(() => setOrder(String(tableOrder(table))), [table.order]);
  // The label field takes the focus when it opens.
  useEffect(() => {
    if (labelDraft !== null) labelInput.current?.focus();
  }, [labelDraft !== null]);

  // A routing rule's id is its key when the ids are usable as keys; a table read from a
  // file can repeat one or leave one empty, and then the position is.
  const idsAreKeys = new Set(rules.map((rule) => rule.id)).size === rules.length && rules.every((rule) => rule.id);
  const rows: Row[] = rules.map((rule, index) => ({ key: idsAreKeys ? rule.id : String(index), index, rule }));

  const changeTable = (change: Partial<RoutingTable>): void => onChange(withTable(routing, tableIndex, change));
  const setRules = (next: RoutingRule[]): void => onChange(withRules(routing, next, tableIndex));
  const move = (from: number, to: number): void => {
    if (to < 0 || to >= rules.length || from === to) return;
    setRules(arrayMove(rules, from, to));
  };
  // `rows` is a new array each render; the screen-reader text reads only each row's key and rule id,
  // so it is keyed on those (as SchemaCanvas keys its own on the attribute names).
  const rowsKey = JSON.stringify(rows.map((row) => [row.key, row.rule.id]));
  const dragAccessibility = useMemo(
    () =>
      routingRulesDragAccessibility(
        intl,
        (JSON.parse(rowsKey) as [string, string][]).map(([key, id]) => ({ key, rule: { id } })),
      ),
    [intl, rowsKey],
  );

  const onDragEnd = ({ active, over }: DragEndEvent): void => {
    if (!over || active.id === over.id) return;
    const from = rows.findIndex((row) => row.key === active.id);
    const to = rows.findIndex((row) => row.key === over.id);
    if (from >= 0 && to >= 0) move(from, to);
  };

  /** An id no routing rule has, for a copy: the id with `-copy`, numbered when that is taken. */
  const copyId = (id: string): string => {
    const taken = new Set(rules.map((rule) => rule.id));
    // A copy of a built-in routing rule is not one of the built-in routing rules.
    const stem = isBuiltIn({ id }) ? id.slice(BUILT_IN_PREFIX.length) : id;
    for (let copy = 1; ; copy += 1) {
      const suffix = copy === 1 ? '-copy' : `-copy-${copy}`;
      // An id has a largest length, so a long one is cut from its end to make room.
      let candidate = `${stem}${suffix}`;
      for (let kept = stem.length - 1; kept > 0 && !RULE_ID_PATTERN.test(candidate); kept -= 1) {
        candidate = `${stem.slice(0, kept)}${suffix}`;
      }
      if (!taken.has(candidate)) return candidate;
    }
  };
  const duplicate = (index: number): void => {
    const source = rules[index];
    const copy: RoutingRule = {
      ...source,
      id: copyId(source.id),
      conditions: source.conditions.map((condition) => ({ ...condition })),
      actions: source.actions.map((action) => ({ ...action })),
    };
    setRules([...rules.slice(0, index + 1), copy, ...rules.slice(index + 1)]);
  };

  // The server refuses a label longer than its limit, so the field does too.
  const labelTooLong = labelDraft !== null && byteLength(labelDraft.trim()) > MAX_LABEL_BYTES;
  const saveLabel = (): void => {
    const next = (labelDraft ?? '').trim();
    if (byteLength(next) > MAX_LABEL_BYTES) return;
    // An empty label is not stored: the table shows its id.
    const { label: _previous, ...rest } = table;
    onChange({
      ...routing,
      tables: routing.tables.map((entry, position) => (position === tableIndex ? { ...rest, ...(next ? { label: next } : {}) } : entry)),
    });
    setLabelDraft(null);
  };

  const queueName = (queueId: string): string => queues?.find((queue) => queue.id === queueId)?.name || queueId;
  const queueKnown = (queueId: string): boolean => queueId === DEFAULT_QUEUE_ID || !queues || queues.some((queue) => queue.id === queueId);

  const stepLabel = (step: string): string => {
    const message = stepMessage(step);
    return message ? intl.formatMessage(message) : step;
  };
  const outcomeText = (rule: RoutingRule): string => {
    const outcome = outcomeOf(rule.actions);
    const settings = intl.formatList(
      outcome.overrides.map((row) => row.key),
      { type: 'conjunction' },
    );
    if (outcome.kind === 'queue') return intl.formatMessage(messages.outcomeQueue, { queue: queueName(outcome.queue) });
    if (outcome.kind === 'override') return intl.formatMessage(messages.outcomeOverride, { settings });
    if (outcome.kind === 'run_from') {
      const step = stepLabel(outcome.startAt);
      return outcome.profile
        ? intl.formatMessage(messages.outcomeRunFromProfile, { step, profile: outcome.profile })
        : intl.formatMessage(messages.outcomeRunFrom, { step });
    }
    return atReviewRouting ? intl.formatMessage(messages.notReviewed) : intl.formatMessage(outcomeKindMessage('no_review', table.stage));
  };
  /** The outcome of a routing rule in the table: its mark, its text, and the settings a new run overrides. */
  const outcomeCell = (rule: RoutingRule): React.ReactNode => {
    const outcome = outcomeOf(rule.actions);
    return (
      <SpaceBetween size="xxxs">
        <span>
          <OutcomeIcon kind={outcome.kind} stage={table.stage} />
          {outcomeText(rule)}
        </span>
        {outcome.kind === 'run_from' && outcome.overrides.length > 0 && (
          <Box color="text-body-secondary">
            {intl.formatMessage(messages.outcomeOverride, {
              settings: intl.formatList(
                outcome.overrides.map((row) => row.key),
                { type: 'conjunction' },
              ),
            })}
          </Box>
        )}
      </SpaceBetween>
    );
  };

  const missingBuiltIns = atReviewRouting ? missingBuiltInRules(table, defaults) : [];
  const restoreBuiltIns = (): void => setRules([...rules, ...missingBuiltIns]);

  const shadowed = shadowedRules(rules);
  // What the rules read or do that the table's step does not have, after a move to another step.
  const stageProblems = ruleStageProblems(rules, table.stage, blueprintMode);
  const stageProblemAt = (index: number) => stageProblems.find((problem) => problem.index === index);
  const inputNames = (names: readonly string[]): string =>
    intl.formatList(
      names.map((name) => {
        const message = inputMessage(name);
        return message ? intl.formatMessage(message) : name;
      }),
      { type: 'conjunction' },
    );
  const unknownQueues = rules.filter((rule) => {
    const queue = queueOf(rule.actions);
    return queue !== '' && !queueKnown(queue);
  });
  const defaultQueue = queueOf(table.default_outcome.actions);
  const defaultQueueUnknown = defaultQueue !== '' && !queueKnown(defaultQueue);

  const namedRule = refusedRuleId(serverError);
  const namedRuleIndex = namedRule ? rules.findIndex((rule) => rule.id === namedRule) : -1;

  const placementsNumber = Number(placements);
  const placementsValid = Number.isInteger(placementsNumber) && placementsNumber >= MIN_PLACEMENTS && placementsNumber <= MAX_PLACEMENTS;
  const orderValid = Number.isInteger(Number(order)) && order.trim() !== '';

  const atRuleLimit = rules.length >= MAX_RULES;
  const ruleLimitReason = intl.formatMessage(messages.ruleLimit, { max: MAX_RULES });

  const columnDefinitions: TableProps.ColumnDefinition<Row>[] = [
    ...(readOnly
      ? []
      : [
          {
            id: 'reorder',
            header: intl.formatMessage(messages.reorderColumn),
            width: 60,
            cell: (row: Row) => <DragHandle sortableId={row.key} label={intl.formatMessage(messages.reorderAria, { id: row.rule.id })} />,
          },
        ]),
    { id: 'position', header: intl.formatMessage(messages.positionColumn), width: 80, cell: (row) => row.index + 1 },
    {
      id: 'id',
      header: intl.formatMessage(messages.idColumn),
      cell: (row) => (
        <SpaceBetween direction="horizontal" size="xs">
          <span>{row.rule.id}</span>
          {isBuiltIn(row.rule) && <Badge>{intl.formatMessage(messages.builtIn)}</Badge>}
        </SpaceBetween>
      ),
    },
    {
      id: 'label',
      header: intl.formatMessage(messages.labelColumn),
      // The label opens the routing rule: to edit it for an Admin, to read it for anyone else.
      cell: (row) => (
        <Link
          ariaLabel={row.rule.label ? undefined : intl.formatMessage(messages.openAria, { id: row.rule.id })}
          onFollow={() => setEditing({ index: row.index, serverError: null })}
        >
          {row.rule.label || '—'}
        </Link>
      ),
    },
    {
      id: 'conditions',
      header: intl.formatMessage(messages.conditionsColumn),
      cell: (row) => (
        <SpaceBetween size="xxxs">
          {row.rule.conditions.length === 0 ? (
            <Box color="text-body-secondary">{intl.formatMessage(messages.noConditions)}</Box>
          ) : (
            <span>
              {intl.formatList(
                row.rule.conditions.map((condition) => conditionText(condition, intl)),
                { type: 'conjunction' },
              )}
            </span>
          )}
          {!policyRuleValidationEnabled && readsPolicyResult(row.rule) && (
            <StatusIndicator type="warning">{intl.formatMessage(warningMessages.policyOff)}</StatusIndicator>
          )}
          {(stageProblemAt(row.index)?.inputs.length ?? 0) > 0 && (
            <StatusIndicator type="warning">
              {intl.formatMessage(messages.rowInputsNotHere, {
                inputs: inputNames(stageProblemAt(row.index)!.inputs),
                count: stageProblemAt(row.index)!.inputs.length,
              })}
            </StatusIndicator>
          )}
        </SpaceBetween>
      ),
    },
    {
      id: 'outcome',
      header: intl.formatMessage(messages.outcomeColumn),
      cell: (row) => (
        <SpaceBetween size="xxxs">
          {outcomeCell(row.rule)}
          {stageProblemAt(row.index)?.outcome && (
            <StatusIndicator type="warning">{intl.formatMessage(messages.rowOutcomeNotHere)}</StatusIndicator>
          )}
        </SpaceBetween>
      ),
    },
    {
      id: 'enabled',
      header: intl.formatMessage(messages.enabledColumn),
      width: 110,
      cell: (row) => (
        <Toggle
          checked={row.rule.enabled}
          // Read-only like the table's switch, so the two look the same to a reader.
          readOnly={readOnly}
          ariaLabel={intl.formatMessage(messages.enabledAria, { id: row.rule.id })}
          onChange={({ detail }) =>
            setRules(rules.map((rule, index) => (index === row.index ? { ...rule, enabled: detail.checked } : rule)))
          }
        />
      ),
    },
    ...(readOnly
      ? []
      : [
          {
            id: 'actions',
            header: intl.formatMessage(messages.actionsColumn),
            width: 100,
            cell: (row: Row) => (
              <ButtonDropdown
                variant="icon"
                expandToViewport
                ariaLabel={intl.formatMessage(messages.actionsAria, { id: row.rule.id })}
                items={[
                  { id: 'edit', text: intl.formatMessage(messages.edit) },
                  {
                    id: 'duplicate',
                    text: intl.formatMessage(messages.duplicate),
                    disabled: atRuleLimit,
                    disabledReason: ruleLimitReason,
                  },
                  { id: 'up', text: intl.formatMessage(messages.moveUp), disabled: row.index === 0 },
                  { id: 'down', text: intl.formatMessage(messages.moveDown), disabled: row.index === rules.length - 1 },
                  { id: 'delete', text: intl.formatMessage(messages.remove) },
                ]}
                onItemClick={({ detail }) => {
                  if (detail.id === 'edit') setEditing({ index: row.index, serverError: null });
                  if (detail.id === 'duplicate') duplicate(row.index);
                  if (detail.id === 'up') move(row.index, row.index - 1);
                  if (detail.id === 'down') move(row.index, row.index + 1);
                  if (detail.id === 'delete') setDeleting(row.index);
                }}
              />
            ),
          },
        ]),
  ];

  const editingRule = editing && editing.index !== null ? rules[editing.index] : null;
  const deletingRule = deleting !== null ? rules[deleting] : undefined;
  // Exported and tested alone: the server reads the first table of a section.
  const alone: RoutingConfig = { ...routing, tables: [table] };
  // The server tests the enabled table of the step, so a table that is off is tested as
  // if it were on: a table is drafted off while another runs, and tested before it is
  // switched on. The panel says so.
  const tested: RoutingConfig = { ...routing, tables: [{ ...table, enabled: true }] };

  const headerActions = (
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      <Box variant="awsui-key-label">{intl.formatMessage(runsAfterMessage)}</Box>
      <RunsAfterSelect value={table.stage} readOnly={readOnly} onChange={(stage) => onChange(setTableStage(routing, tableIndex, stage))} />
      {usesOrder(table.stage) && (
        <>
          <Box variant="awsui-key-label">{intl.formatMessage(messages.orderLabel)}</Box>
          {/* A reader sees the order as text: a read-only field looks like one to type in. */}
          {readOnly ? (
            <Box>{intl.formatNumber(tableOrder(table))}</Box>
          ) : (
            <div style={{ width: 90 }}>
              <Input
                type="number"
                inputMode="numeric"
                value={order}
                invalid={!orderValid}
                ariaLabel={intl.formatMessage(messages.orderLabel)}
                onChange={({ detail }) => {
                  setOrder(detail.value);
                  const parsed = Number(detail.value);
                  if (detail.value.trim() && Number.isInteger(parsed)) onChange(setTableOrder(routing, tableIndex, parsed));
                }}
              />
            </div>
          )}
        </>
      )}
      <Toggle
        checked={tableEnabled(table)}
        readOnly={readOnly}
        ariaLabel={intl.formatMessage(messages.tableOnAria, { label })}
        onChange={({ detail }) => onChange(setTableEnabled(routing, tableIndex, detail.checked))}
      >
        {intl.formatMessage(tableEnabled(table) ? messages.tableOn : messages.tableOff)}
      </Toggle>
      {!readOnly && (
        <>
          <ButtonDropdown
            loading={dmnBusy}
            ariaLabel={intl.formatMessage(messages.moreActionsAria, { label })}
            expandToViewport
            items={[
              { id: 'import', text: intl.formatMessage(messages.importDmn) },
              { id: 'export-1.5', text: intl.formatMessage(messages.exportDmn15) },
              {
                id: 'export-1.3',
                text: intl.formatMessage(messages.exportDmn13),
                secondaryText: intl.formatMessage(messages.exportDmn13Hint),
              },
              ...(atReviewRouting
                ? [
                    {
                      id: 'restore',
                      text: intl.formatMessage(messages.restoreBuiltIn),
                      disabled: missingBuiltIns.length === 0,
                      disabledReason: intl.formatMessage(messages.restoreBuiltInNone),
                    },
                  ]
                : []),
              {
                id: 'delete-table',
                text: intl.formatMessage(messages.deleteTable),
                disabled: !canDelete,
                disabledReason: intl.formatMessage(messages.deleteTableLast),
              },
            ]}
            onItemClick={({ detail }) => {
              if (detail.id === 'import') dmn.current?.importDmn();
              if (detail.id === 'export-1.5') dmn.current?.exportDmn('1.5');
              if (detail.id === 'export-1.3') dmn.current?.exportDmn('1.3');
              if (detail.id === 'restore') restoreBuiltIns();
              if (detail.id === 'delete-table') setDeletingTable(true);
            }}
          >
            {intl.formatMessage(messages.moreActions)}
          </ButtonDropdown>
          <Button
            variant="primary"
            ariaLabel={intl.formatMessage(messages.addRuleAria, { label })}
            disabled={atRuleLimit}
            disabledReason={atRuleLimit ? ruleLimitReason : undefined}
            onClick={() => setEditing({ index: null, serverError: null })}
          >
            {intl.formatMessage(messages.addRule)}
          </Button>
        </>
      )}
    </SpaceBetween>
  );

  const title =
    labelDraft === null ? (
      <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
        <span>{label}</span>
        {!readOnly && (
          <Button
            variant="inline-icon"
            iconName="edit"
            ariaLabel={intl.formatMessage(messages.editLabel, { label })}
            onClick={() => setLabelDraft(table.label ?? '')}
          />
        )}
      </SpaceBetween>
    ) : (
      <SpaceBetween direction="horizontal" size="xs" alignItems="start">
        <FormField errorText={labelTooLong ? intl.formatMessage(messages.labelTooLong, { max: MAX_LABEL_BYTES }) : undefined}>
          <Input
            value={labelDraft}
            ref={labelInput}
            placeholder={table.id}
            invalid={labelTooLong}
            ariaLabel={intl.formatMessage(messages.labelInput)}
            onChange={({ detail }) => setLabelDraft(detail.value)}
            onKeyDown={({ detail }) => {
              if (detail.key === 'Enter') saveLabel();
              if (detail.key === 'Escape') setLabelDraft(null);
            }}
          />
        </FormField>
        <Button disabled={labelTooLong} onClick={saveLabel}>
          {intl.formatMessage(messages.labelSave)}
        </Button>
        <Button variant="link" onClick={() => setLabelDraft(null)}>
          {intl.formatMessage(messages.labelCancel)}
        </Button>
      </SpaceBetween>
    );

  return (
    <>
      <Container
        header={
          <Header
            variant="h2"
            counter={intl.formatMessage(messages.counter, { count: rules.length })}
            description={intl.formatMessage(atReviewRouting ? messages.description : messages.hookDescription)}
            actions={headerActions}
          >
            {title}
          </Header>
        }
      >
        {!readOnly && (
          <RoutingDmnControls
            ref={dmn}
            routing={alone}
            profileName={routing.tables.length > 1 ? `${profileName}-${table.id}` : profileName}
            // The file's routing rules and default outcome replace the table's; where it runs and its name
            // stay, and so does its engine when the file names none (routingFromDmn).
            onImport={(imported) => {
              const [read] = imported.tables;
              changeTable({ rules: read.rules, default_outcome: read.default_outcome, hit_policy: read.hit_policy, engine: read.engine });
            }}
            onBusyChange={setDmnBusy}
            tabShown={tabShown}
          />
        )}
        <SpaceBetween size="m">
          {atReviewRouting && !reviewRoutingEnabled && (
            <Alert
              type="warning"
              action={<Button onClick={onOpenProcessingSettings}>{intl.formatMessage(warningMessages.openProcessingSettings)}</Button>}
            >
              {intl.formatMessage(warningMessages.reviewRoutingOff)}
            </Alert>
          )}
          {atReviewRouting && defaultQueueOff && (
            <Alert type="warning">
              <FormattedMessage
                {...warningMessages.defaultQueueOff}
                values={{ link: (chunks) => <Link href={reviewManagementHref()}>{chunks}</Link> }}
              />
            </Alert>
          )}
          {problems.includes('reviewRoutingTaken') && <Alert type="warning">{intl.formatMessage(messages.reviewRoutingTaken)}</Alert>}
          {problems.includes('notInBlueprintMode') && (
            <Alert type="warning">
              {intl.formatMessage(messages.notInBlueprintModeRefused, {
                stage: intl.formatMessage(stageMessage(table.stage) ?? runsAfterMessage),
              })}
            </Alert>
          )}
          {!orderValid && <Alert type="warning">{intl.formatMessage(messages.orderInvalid)}</Alert>}
          {serverError && (
            <Alert
              type="error"
              header={intl.formatMessage(messages.serverErrorHeader)}
              action={
                !readOnly && namedRuleIndex >= 0 ? (
                  <Button onClick={() => setEditing({ index: namedRuleIndex, serverError })}>
                    {intl.formatMessage(messages.editNamedRule, { id: namedRule ?? '' })}
                  </Button>
                ) : undefined
              }
            >
              {serverError}
            </Alert>
          )}
          {shadowed.length > 0 && (
            <Alert type="warning" header={intl.formatMessage(messages.shadowedHeader)}>
              <ul>
                {shadowed.map((entry) => (
                  <li key={entry.ruleId}>{intl.formatMessage(messages.shadowedItem, { rule: entry.ruleId, earlier: entry.shadowedBy })}</li>
                ))}
              </ul>
            </Alert>
          )}
          {stageProblems.length > 0 && (
            <Alert type="warning" header={intl.formatMessage(messages.stageProblemsHeader)}>
              <SpaceBetween size="xxs">
                <span>{intl.formatMessage(messages.stageProblemsBody)}</span>
                <ul>
                  {stageProblems.map((problem) => (
                    <React.Fragment key={problem.index}>
                      {problem.inputs.length > 0 && (
                        <li>
                          {intl.formatMessage(messages.stageProblemInputs, {
                            rule: problem.ruleId,
                            inputs: inputNames(problem.inputs),
                            count: problem.inputs.length,
                          })}
                        </li>
                      )}
                      {problem.outcome && <li>{intl.formatMessage(messages.stageProblemOutcome, { rule: problem.ruleId })}</li>}
                    </React.Fragment>
                  ))}
                </ul>
              </SpaceBetween>
            </Alert>
          )}
          {(unknownQueues.length > 0 || defaultQueueUnknown) && (
            <Alert type="warning" header={intl.formatMessage(messages.unknownQueueHeader)}>
              <ul>
                {unknownQueues.map((rule) => (
                  <li key={rule.id}>{intl.formatMessage(messages.unknownQueueItem, { rule: rule.id, queue: queueOf(rule.actions) })}</li>
                ))}
                {defaultQueueUnknown && <li>{intl.formatMessage(messages.unknownDefaultQueue, { queue: defaultQueue })}</li>}
              </ul>
            </Alert>
          )}

          <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd} accessibility={dragAccessibility}>
            <SortableContext items={rows.map((row) => row.key)} strategy={verticalListSortingStrategy}>
              <Table
                variant="embedded"
                trackBy="key"
                items={rows}
                columnDefinitions={columnDefinitions}
                wrapLines
                empty={
                  <TableEmptyState
                    title={intl.formatMessage(messages.emptyTitle)}
                    description={intl.formatMessage(atReviewRouting ? messages.emptyAtReviewRouting : messages.emptyDescription)}
                    action={
                      readOnly || missingBuiltIns.length === 0 ? undefined : (
                        <Button onClick={restoreBuiltIns}>{intl.formatMessage(messages.restoreBuiltIn)}</Button>
                      )
                    }
                  />
                }
              />
            </SortableContext>
          </DndContext>

          <DefaultOutcome
            table={table}
            onChange={(outcome) => changeTable({ default_outcome: outcome })}
            queues={queues ?? []}
            profiles={profiles}
            currentProfile={profileName}
            blueprintMode={blueprintMode}
            readOnly={readOnly}
          />
          {showPlacements && (
            <FormField
              label={intl.formatMessage(messages.placementsLabel)}
              description={intl.formatMessage(messages.placementsDescription)}
              errorText={
                placementsValid ? undefined : intl.formatMessage(messages.placementsError, { min: MIN_PLACEMENTS, max: MAX_PLACEMENTS })
              }
            >
              <Input
                type="number"
                inputMode="numeric"
                value={placements}
                disabled={readOnly}
                onChange={({ detail }) => {
                  setPlacements(detail.value);
                  const parsed = Number(detail.value);
                  if (detail.value.trim() && Number.isInteger(parsed) && parsed >= MIN_PLACEMENTS && parsed <= MAX_PLACEMENTS) {
                    onChange({ ...routing, max_consecutive_placements: parsed });
                  }
                }}
              />
            </FormField>
          )}

          {/* The server's test runs the Review Routing step's table, so a table at a hook point has none. */}
          {!readOnly && atReviewRouting && (
            <RoutingTestPanel
              routing={tested}
              note={tableEnabled(table) ? undefined : intl.formatMessage(messages.testOff)}
              queueName={queueName}
              onResult={setLastTest}
            />
          )}
        </SpaceBetween>
      </Container>

      <RoutingRuleModal
        visible={editing !== null}
        rule={editingRule}
        otherIds={rules.filter((_rule, index) => index !== editing?.index).map((rule) => rule.id)}
        queues={queues ?? []}
        classes={classes}
        policyClasses={policyClasses}
        tableId={table.id}
        stage={table.stage}
        blueprintMode={blueprintMode}
        profiles={profiles}
        currentProfile={profileName}
        serverError={editing?.serverError ?? null}
        readOnly={readOnly}
        lastTest={lastTest}
        tabShown={tabShown}
        openDialog={openDialog}
        onDismiss={() => setEditing(null)}
        onSave={(rule) => {
          setRules(
            editing?.index === null || editing === null
              ? [...rules, rule]
              : rules.map((existing, index) => (index === editing.index ? rule : existing)),
          );
          setEditing(null);
        }}
      />

      {!readOnly && (
        <Modal
          visible={tabShown && deletingRule !== undefined}
          onDismiss={() => setDeleting(null)}
          closeAriaLabel={intl.formatMessage(messages.closeAria)}
          header={intl.formatMessage(messages.deleteHeader, { id: deletingRule?.id ?? '' })}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={() => setDeleting(null)}>
                  {intl.formatMessage(messages.deleteCancel)}
                </Button>
                <Button
                  variant="primary"
                  onClick={() => {
                    setRules(rules.filter((_rule, index) => index !== deleting));
                    setDeleting(null);
                  }}
                >
                  {intl.formatMessage(messages.deleteConfirm)}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          {intl.formatMessage(messages.deleteBody)}
        </Modal>
      )}

      {!readOnly && (
        <Modal
          visible={tabShown && deletingTable}
          onDismiss={() => setDeletingTable(false)}
          closeAriaLabel={intl.formatMessage(messages.closeAria)}
          header={intl.formatMessage(messages.deleteTableHeader, { label })}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={() => setDeletingTable(false)}>
                  {intl.formatMessage(messages.deleteCancel)}
                </Button>
                <Button
                  variant="primary"
                  onClick={() => {
                    setDeletingTable(false);
                    onDelete();
                  }}
                >
                  {intl.formatMessage(messages.deleteConfirm)}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          {intl.formatMessage(messages.deleteTableBody)}
        </Modal>
      )}
    </>
  );
};

export default RoutingTableEditor;
