// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The dialog for one routing rule, in three groups: the routing rule (its id and label,
// whether it is enabled), its conditions, and its outcome with the reason the reviewer
// reads. The outcomes and inputs offered are those of the stage the table runs at. The
// dialog edits a copy; the table changes when the dialog is saved, and the profile
// changes when the configuration page is saved. The server checks the routing
// rule then, and what it refuses is shown here (`serverError`) with the edits kept.
// Under the reason, the dialog shows the reason of the document last tested on the tab,
// when that test matched this routing rule.
//
// The dialog is shown to every role. For anyone but an Admin it is read-only: the same
// groups, nothing to change, and Close in place of Cancel and Save.
import React, { useEffect, useRef, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  ColumnLayout,
  Container,
  Form,
  FormField,
  Header,
  Input,
  Modal,
  SpaceBetween,
  Toggle,
} from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import type { RoutingTestResult } from '../../graphql/generated/operation-types';
import { useEditedProfileHookOnly } from '../../contexts/hook-only-profile';
import useUnsavedChangesGuard from '../../hooks/use-unsaved-changes-guard';
import ReasonField, { byteLength } from './ReasonField';
import RoutingConditionsEditor, { conditionProblems } from './RoutingConditionsEditor';
import RoutingOutcomeEditor, { type QueueChoice } from './RoutingOutcomeEditor';
import { TestedReason } from './RoutingTestPanel';
import { actionsOf, outcomeKindsFor, outcomeOf, outcomeProblems, outcomeValid, sameOutcome, type OutcomeDraft } from './routing-actions';
import { REVIEW_ROUTING_STAGE, isHookStage } from './routing-stages';
import {
  DEFAULT_QUEUE_ID,
  MAX_CONDITIONS,
  MAX_LABEL_BYTES,
  MAX_REASON_BYTES,
  RULE_ID_PATTERN,
  withQueue,
  type RoutingRule,
} from './routing-types';

export type { QueueChoice };

const messages = defineMessages<{
  createHeader: NoMessageValues;
  editHeader: { readonly id: string };
  viewHeader: { readonly id: string };
  cancel: NoMessageValues;
  save: NoMessageValues;
  close: NoMessageValues;
  serverErrorHeader: NoMessageValues;
  ruleGroup: NoMessageValues;
  idLabel: NoMessageValues;
  idDescription: NoMessageValues;
  idConstraint: NoMessageValues;
  idRequired: NoMessageValues;
  idInvalid: NoMessageValues;
  idTaken: NoMessageValues;
  labelLabel: NoMessageValues;
  labelDescription: NoMessageValues;
  labelDescriptionHook: NoMessageValues;
  labelTooLong: { readonly max: number };
  closeAria: NoMessageValues;
  unsavedDraft: NoMessageValues;
  discardDraft: NoMessageValues;
  enabledLabel: NoMessageValues;
  enabledDescription: NoMessageValues;
  enabledOn: NoMessageValues;
  enabledOff: NoMessageValues;
  conditionsGroup: NoMessageValues;
  conditionsCounter: { readonly count: number; readonly max: number };
  conditionsDescription: NoMessageValues;
  outcomeGroup: NoMessageValues;
  outcomeLabel: NoMessageValues;
  queueLabel: NoMessageValues;
  previewLabel: NoMessageValues;
  previewNote: NoMessageValues;
}>({
  createHeader: {
    id: 'routing.ruleModal.createHeader',
    defaultMessage: 'Add routing rule',
    description: 'Title of the dialog that adds a routing rule.',
  },
  editHeader: {
    id: 'routing.ruleModal.editHeader',
    defaultMessage: 'Edit routing rule {id}',
    description: 'Title of the dialog that edits a routing rule. {id} is the id of the routing rule.',
  },
  viewHeader: {
    id: 'routing.ruleModal.viewHeader',
    defaultMessage: 'Routing rule {id}',
    description: 'Title of the dialog that shows a routing rule to a user who cannot change it. {id} is the id of the routing rule.',
  },
  cancel: {
    id: 'routing.ruleModal.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the routing rule dialog without keeping the edits.',
  },
  save: {
    id: 'routing.ruleModal.save',
    defaultMessage: 'Save routing rule',
    description: 'Button that keeps the edits of the routing rule dialog in the table.',
  },
  close: {
    id: 'routing.ruleModal.close',
    defaultMessage: 'Close',
    description: 'Button that closes the routing rule dialog for a user who cannot change the routing rule.',
  },
  serverErrorHeader: {
    id: 'routing.ruleModal.serverErrorHeader',
    defaultMessage: 'The configuration was not saved',
    description:
      'Heading of the error shown in the routing rule dialog when the server refused the configuration because of this routing rule.',
  },
  ruleGroup: {
    id: 'routing.ruleModal.ruleGroup',
    defaultMessage: 'Routing rule',
    description: 'Heading of the first group of the routing rule dialog: the id, the label and whether the routing rule is enabled.',
  },
  idLabel: {
    id: 'routing.ruleModal.idLabel',
    defaultMessage: 'Routing rule id',
    description: 'Label of the field that holds the id of a routing rule.',
  },
  idDescription: {
    id: 'routing.ruleModal.idDescription',
    defaultMessage: 'Recorded on each document it places.',
    description: 'One-line help under the label of the id field of a routing rule. Kept to one line, so the id and the label stay level.',
  },
  idConstraint: {
    id: 'routing.ruleModal.idConstraint',
    defaultMessage: 'Lower-case letters, digits, hyphens, dots and underscores. It cannot be changed later.',
    description: 'What an id of a routing rule may hold, and that it is fixed once saved, shown under the id field.',
  },
  idRequired: { id: 'routing.ruleModal.idRequired', defaultMessage: 'Enter an id.', description: 'Error under an empty routing rule id.' },
  idInvalid: {
    id: 'routing.ruleModal.idInvalid',
    defaultMessage: 'Use 1 to 64 lower-case letters, digits, hyphens, dots or underscores, starting with a letter or a digit.',
    description: 'Error under a routing rule id that is not in the allowed form.',
  },
  idTaken: {
    id: 'routing.ruleModal.idTaken',
    defaultMessage: 'Another routing rule has this id.',
    description: 'Error under a routing rule id that another routing rule of the table uses.',
  },
  labelLabel: {
    id: 'routing.ruleModal.labelLabel',
    defaultMessage: 'Label',
    description: 'Label of the field that holds the name of a routing rule shown to people.',
  },
  labelDescription: {
    id: 'routing.ruleModal.labelDescription',
    defaultMessage: 'The name reviewers see on a document it placed in a queue.',
    description: 'One-line help under the label of the label field of a routing rule at the Review Routing step.',
  },
  labelDescriptionHook: {
    id: 'routing.ruleModal.labelDescriptionHook',
    defaultMessage: "The name a document's history shows when it matches.",
    description:
      'One-line help under the label of the label field of a routing rule in a table after OCR, classification, extraction or policy rule validation, which places no document in a queue.',
  },
  labelTooLong: {
    id: 'routing.ruleModal.labelTooLong',
    defaultMessage: 'Use at most {max, number} bytes.',
    description: 'Error under the label field of a routing rule when the label is longer than the server takes. {max} is the limit.',
  },
  unsavedDraft: {
    id: 'routing.ruleModal.unsavedDraft',
    defaultMessage: 'The routing rule dialog has changes that are not in the table yet. Are you sure you want to leave?',
    description:
      'Browser confirmation when the user leaves the configuration page (a link, Back, closing the tab) while the routing rule dialog holds edits not yet kept with Save routing rule.',
  },
  discardDraft: {
    id: 'routing.ruleModal.discardDraft',
    defaultMessage: 'The routing rule dialog has changes that are not in the table yet. Discard them and open the other routing rule?',
    description:
      'Browser confirmation when the user picks a routing rule on the Workflow tab while the dialog of another routing rule holds edits not yet kept with Save routing rule. Cancel goes back to those edits.',
  },
  closeAria: {
    id: 'routing.ruleModal.closeAria',
    defaultMessage: 'Close dialog',
    description: 'Accessible name of the close button in the corner of the routing rule dialog.',
  },
  enabledLabel: {
    id: 'routing.ruleModal.enabledLabel',
    defaultMessage: 'Enabled',
    description: 'Label of the switch that turns a routing rule on or off.',
  },
  enabledDescription: {
    id: 'routing.ruleModal.enabledDescription',
    defaultMessage: 'A disabled routing rule is kept in the table and never evaluated.',
    description: 'Help under the label of the switch that turns a routing rule on or off.',
  },
  enabledOn: {
    id: 'routing.ruleModal.enabledOn',
    defaultMessage: 'Enabled',
    description: 'Text beside the switch of a routing rule that is on.',
  },
  enabledOff: {
    id: 'routing.ruleModal.enabledOff',
    defaultMessage: 'Disabled',
    description: 'Text beside the switch of a routing rule that is off.',
  },
  conditionsGroup: {
    id: 'routing.ruleModal.conditionsGroup',
    defaultMessage: 'Conditions',
    description: 'Heading of the second group of the routing rule dialog: the conditions of the routing rule.',
  },
  conditionsCounter: {
    id: 'routing.ruleModal.conditionsCounter',
    defaultMessage: '({count, number}/{max, number})',
    description:
      'Counter beside the Conditions heading of the routing rule dialog. {count} is the number of conditions and {max} the most a routing rule can have.',
  },
  conditionsDescription: {
    id: 'routing.ruleModal.conditionsDescription',
    defaultMessage: 'The routing rule matches a document when every condition holds.',
    description: 'Help under the Conditions heading of the routing rule dialog.',
  },
  outcomeGroup: {
    id: 'routing.ruleModal.outcomeGroup',
    defaultMessage: 'Outcome and reason',
    description:
      'Heading of the third group of the routing rule dialog: what happens to a matching document, and the reason the reviewer reads.',
  },
  outcomeLabel: {
    id: 'routing.ruleModal.outcomeLabel',
    defaultMessage: 'When the routing rule matches',
    description: 'Label of the choice of what a routing rule does with a document it matches.',
  },
  queueLabel: {
    id: 'routing.ruleModal.queueLabel',
    defaultMessage: 'Review queue',
    description: 'Label of the list of review queues a routing rule can send documents to.',
  },
  previewLabel: {
    id: 'routing.ruleModal.previewLabel',
    defaultMessage: 'Reason for the document last tested',
    description:
      'Label, under the reason field of the routing rule dialog, of the reason a reviewer would read on the document last tested on the Routing Rules tab, shown when that test matched this routing rule.',
  },
  previewNote: {
    id: 'routing.ruleModal.previewNote',
    defaultMessage: 'From the last test on this tab, with the routing rule as it was then. Test again to see a change.',
    description: 'Note under the reason of the document last tested, in the routing rule dialog.',
  },
});

/** A new routing rule: to the Default queue at the Review Routing step, with no action at a hook point. */
const newRule = (stage: string): RoutingRule => ({
  id: '',
  label: '',
  enabled: true,
  conditions: [],
  actions: isHookStage(stage) ? [] : withQueue(DEFAULT_QUEUE_ID),
  reason: '',
});

/** A routing rule dialog that is open. */
export interface OpenRuleDialog {
  tableId?: string;
  /** None for a new routing rule. */
  ruleId?: string;
  /** Asks before a change in the dialog is discarded. True to go on; true without asking when nothing changed. */
  confirmDiscard: () => boolean;
  close: () => void;
}

interface RoutingRuleModalProps {
  visible: boolean;
  /** The routing rule being edited; null adds a new one. */
  rule: RoutingRule | null;
  /** The ids of the other routing rules of the table. */
  otherIds: readonly string[];
  queues: readonly QueueChoice[];
  classes: unknown;
  policyClasses: unknown;
  /** The id of the routing table the routing rule belongs to, for the conditions' Validate. */
  tableId?: string;
  /** When the table runs: it decides the outcomes and the inputs offered. */
  stage?: string;
  /** True when the profile uses Blueprint mode, which runs a document again from fewer steps. */
  blueprintMode?: boolean;
  /** The configuration profiles a document can run again under. */
  profiles?: readonly string[];
  /** The profile being edited. */
  currentProfile?: string;
  /** What the server refused about this routing rule on the last save of the configuration. */
  serverError?: string | null;
  /** Show the routing rule and offer no change (anyone but an Admin). */
  readOnly?: boolean;
  /**
   * What the tab's test panel last answered. When that test matched this routing rule,
   * the dialog shows the reason the tested document would be placed with.
   */
  lastTest?: RoutingTestResult | null;
  /** False while another tab of the page is shown: the dialog hides with its tab. */
  tabShown?: boolean;
  /**
   * Holds this dialog while it is open, hidden or not. The dialogs of the page's routing
   * tables share it, so that opening a routing rule closes the one already open.
   */
  openDialog?: React.MutableRefObject<OpenRuleDialog | null>;
  onDismiss: () => void;
  onSave: (rule: RoutingRule) => void;
}

const RoutingRuleModal = ({
  visible,
  rule,
  otherIds,
  queues,
  classes,
  policyClasses,
  tableId,
  stage = REVIEW_ROUTING_STAGE,
  blueprintMode = false,
  profiles = [],
  currentProfile,
  serverError = null,
  readOnly = false,
  lastTest = null,
  tabShown = true,
  openDialog,
  onDismiss,
  onSave,
}: RoutingRuleModalProps): React.JSX.Element => {
  const intl = useIntl();
  const hookOnly = useEditedProfileHookOnly();
  const [draft, setDraft] = useState<RoutingRule>(rule ?? newRule(stage));
  const [outcome, setOutcome] = useState<OutcomeDraft>(outcomeOf((rule ?? newRule(stage)).actions));
  const [submitted, setSubmitted] = useState(false);
  // Counts the times the dialog opened: the conditions editor starts afresh each time.
  const [opened, setOpened] = useState(0);

  // Leaving the page loses the dialog's edits, which are not in the form yet, so it asks
  // first while the dialog holds a change. A change of tab keeps them: the tab stays
  // mounted.
  const initial = rule ?? newRule(stage);
  const changed =
    visible && !readOnly && (JSON.stringify(draft) !== JSON.stringify(initial) || !sameOutcome(outcome, outcomeOf(initial.actions)));
  useUnsavedChangesGuard(changed, intl.formatMessage(messages.unsavedDraft));

  // Kept up to date on each render and cleared only once closed, so a table that opens a
  // routing rule in the same render as this dialog changes still finds it.
  const self = useRef<OpenRuleDialog | null>(null);
  const leaveOpenDialog = (): void => {
    if (openDialog && openDialog.current === self.current) openDialog.current = null;
  };
  useEffect(() => {
    if (!openDialog) return;
    if (!visible) {
      leaveOpenDialog();
      return;
    }
    self.current = {
      tableId,
      ruleId: rule?.id,
      confirmDiscard: () => !changed || window.confirm(intl.formatMessage(messages.discardDraft)),
      close: onDismiss,
    };
    openDialog.current = self.current;
  });
  useEffect(() => leaveOpenDialog, []);

  // The dialog hides while another tab is shown, as browser Back can do under it. A change
  // is kept, and shows again with the tab; with none there is nothing to keep, so it closes.
  useEffect(() => {
    if (!tabShown && visible && !changed) onDismiss();
  }, [tabShown]);

  // A fresh copy each time the dialog opens, for the routing rule it opens on. The form can
  // be given the same section again under an open dialog, as after a save, so the routing
  // rule is compared by what it holds: an equal one keeps what was typed.
  const opensOn = JSON.stringify(rule);
  useEffect(() => {
    if (visible) {
      const start = rule ?? newRule(stage);
      setDraft(start);
      setOutcome(outcomeOf(start.actions));
      setSubmitted(false);
      setOpened((count) => count + 1);
    }
  }, [visible, opensOn, stage]);

  const isNew = rule === null;
  const id = draft.id.trim();
  let idError: string | undefined;
  if (!id) idError = intl.formatMessage(messages.idRequired);
  else if (!RULE_ID_PATTERN.test(id)) idError = intl.formatMessage(messages.idInvalid);
  else if (otherIds.includes(id)) idError = intl.formatMessage(messages.idTaken);

  const toQueue = outcome.kind === 'queue';
  const problems = outcomeProblems(outcome, stage, blueprintMode, { hookOnly, name: currentProfile });
  const conditionsValid = draft.conditions.every((condition) => Object.keys(conditionProblems(condition, stage)).length === 0);
  const reasonValid = !toQueue || byteLength(draft.reason) <= MAX_REASON_BYTES;
  const labelTooLong = byteLength(draft.label.trim()) > MAX_LABEL_BYTES;
  const valid = !idError && outcomeValid(problems) && conditionsValid && reasonValid && !labelTooLong;

  // The last test, when it matched this routing rule and its answer holds a reason.
  const tested =
    rule !== null && lastTest !== null && lastTest.matchedRuleId === rule.id && (lastTest.reason ?? '').trim() ? lastTest : null;

  const submit = (): void => {
    setSubmitted(true);
    if (!valid) return;
    onSave({
      ...draft,
      id,
      label: draft.label.trim(),
      conditions: draft.conditions.map((condition) => ({ ...condition, path: condition.path.trim(), test: condition.test.trim() })),
      // The actions are kept as they were read unless the outcome changed, so opening and
      // saving a routing rule changes nothing the dialog does not show.
      actions: sameOutcome(outcome, outcomeOf(draft.actions)) ? draft.actions : actionsOf(outcome),
      // A reason is for a reviewer: an outcome with no queue has none.
      reason: toQueue ? draft.reason : '',
    });
  };

  let header = intl.formatMessage(messages.createHeader);
  if (rule) header = intl.formatMessage(readOnly ? messages.viewHeader : messages.editHeader, { id: rule.id });

  return (
    <Modal
      visible={visible && tabShown}
      size="large"
      onDismiss={onDismiss}
      closeAriaLabel={intl.formatMessage(messages.closeAria)}
      header={header}
      footer={
        <Box float="right">
          {readOnly ? (
            <Button variant="primary" onClick={onDismiss}>
              {intl.formatMessage(messages.close)}
            </Button>
          ) : (
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={onDismiss}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" onClick={submit}>
                {intl.formatMessage(messages.save)}
              </Button>
            </SpaceBetween>
          )}
        </Box>
      }
    >
      <Form>
        <SpaceBetween size="l">
          {serverError && (
            <Alert type="error" header={intl.formatMessage(messages.serverErrorHeader)}>
              {serverError}
            </Alert>
          )}

          <Container header={<Header variant="h3">{intl.formatMessage(messages.ruleGroup)}</Header>}>
            <SpaceBetween size="m">
              {/* Both fields have a one-line description, so the two inputs stay level; the
                  longer detail goes under the input as constraint text. */}
              <ColumnLayout columns={2}>
                <FormField
                  label={intl.formatMessage(messages.idLabel)}
                  description={intl.formatMessage(messages.idDescription)}
                  constraintText={intl.formatMessage(messages.idConstraint)}
                  errorText={submitted ? idError : undefined}
                >
                  <Input
                    value={draft.id}
                    disabled={!isNew && !readOnly}
                    readOnly={readOnly}
                    onChange={({ detail }) => setDraft((current) => ({ ...current, id: detail.value }))}
                  />
                </FormField>
                <FormField
                  label={intl.formatMessage(messages.labelLabel)}
                  description={intl.formatMessage(isHookStage(stage) ? messages.labelDescriptionHook : messages.labelDescription)}
                  errorText={labelTooLong ? intl.formatMessage(messages.labelTooLong, { max: MAX_LABEL_BYTES }) : undefined}
                >
                  <Input
                    value={draft.label}
                    readOnly={readOnly}
                    onChange={({ detail }) => setDraft((current) => ({ ...current, label: detail.value }))}
                  />
                </FormField>
              </ColumnLayout>
              <FormField label={intl.formatMessage(messages.enabledLabel)} description={intl.formatMessage(messages.enabledDescription)}>
                <Toggle
                  checked={draft.enabled}
                  readOnly={readOnly}
                  onChange={({ detail }) => setDraft((current) => ({ ...current, enabled: detail.checked }))}
                >
                  {intl.formatMessage(draft.enabled ? messages.enabledOn : messages.enabledOff)}
                </Toggle>
              </FormField>
            </SpaceBetween>
          </Container>

          <Container
            header={
              <Header
                variant="h3"
                counter={intl.formatMessage(messages.conditionsCounter, { count: draft.conditions.length, max: MAX_CONDITIONS })}
                description={intl.formatMessage(messages.conditionsDescription)}
              >
                {intl.formatMessage(messages.conditionsGroup)}
              </Header>
            }
          >
            <RoutingConditionsEditor
              key={opened}
              conditions={draft.conditions}
              onChange={(conditions) => setDraft((current) => ({ ...current, conditions }))}
              classes={classes}
              policyClasses={policyClasses}
              showProblems={submitted}
              readOnly={readOnly}
              tableId={tableId}
              ruleId={id || undefined}
              stage={stage}
            />
          </Container>

          <Container header={<Header variant="h3">{intl.formatMessage(messages.outcomeGroup)}</Header>}>
            <SpaceBetween size="m">
              <RoutingOutcomeEditor
                value={outcome}
                onChange={setOutcome}
                kinds={outcomeKindsFor(stage)}
                stage={stage}
                blueprintMode={blueprintMode}
                problems={problems}
                showProblems={submitted}
                label={intl.formatMessage(messages.outcomeLabel)}
                queueLabel={intl.formatMessage(messages.queueLabel)}
                queues={queues}
                profiles={profiles}
                currentProfile={currentProfile}
                readOnly={readOnly}
              />
              {toQueue && (
                <ReasonField
                  value={draft.reason}
                  onChange={(reason) => setDraft((current) => ({ ...current, reason }))}
                  readOnly={readOnly}
                  conditions={draft.conditions}
                  maxBytes={MAX_REASON_BYTES}
                />
              )}
              {toQueue && tested && (
                <div>
                  <Box variant="awsui-key-label">{intl.formatMessage(messages.previewLabel)}</Box>
                  <TestedReason result={tested} />
                  <Box variant="small" color="text-body-secondary">
                    {intl.formatMessage(messages.previewNote)}
                  </Box>
                </div>
              )}
            </SpaceBetween>
          </Container>
        </SpaceBetween>
      </Form>
    </Modal>
  );
};

export default RoutingRuleModal;
