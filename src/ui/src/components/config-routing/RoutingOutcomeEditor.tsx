// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The outcome of a routing rule, or of a table's default outcome: one choice among the
// outcomes the table's stage offers, then the fields of that choice. A review queue; no
// action; running the document again from a step, under another profile and/or with
// overrides; or overriding the settings of later steps. The editor holds a draft (see
// routing-actions.ts) and says what is wrong with it once `showProblems` is set; the
// caller stores the draft's actions.
import React from 'react';
import {
  AttributeEditor,
  Box,
  FormField,
  Icon,
  Input,
  RadioGroup,
  Select,
  SpaceBetween,
  type IconProps,
  type RadioGroupProps,
  type SelectProps,
} from '@cloudscape-design/components';
import { defineMessages, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';

import { useEditedProfileHookOnly } from '../../contexts/hook-only-profile';
import { HOOK_ONLY_POLICY } from '../../utils/hook-only-policy';
import { hookOnlyFieldMessages } from '../common/hook-only-messages';
import { stepMessage } from '../run-plan/StartStepPicker';
import {
  overrideIsHookOnly,
  overrideKey,
  overrideKeysFor,
  startStepsFor,
  type OutcomeDraft,
  type OutcomeProblems,
  type OverrideRow,
  type OverrideRowProblems,
  type OverrideValueProblem,
} from './routing-actions';
import { REVIEW_ROUTING_STAGE, isHookStage } from './routing-stages';
import type { OutcomeKind } from './routing-types';

const messages = defineMessages<{
  outcomeQueue: NoMessageValues;
  outcomeQueueDescription: NoMessageValues;
  outcomeNoReview: NoMessageValues;
  outcomeNoReviewDescription: NoMessageValues;
  outcomeNoAction: NoMessageValues;
  outcomeNoActionDescription: NoMessageValues;
  outcomeRunFrom: NoMessageValues;
  outcomeRunFromDescription: NoMessageValues;
  outcomeOverride: NoMessageValues;
  outcomeOverrideDescription: NoMessageValues;
  kindNotHere: NoMessageValues;
  queuePlaceholder: NoMessageValues;
  queueRequired: NoMessageValues;
  queueEmpty: NoMessageValues;
  startAtLabel: NoMessageValues;
  startAtDescription: NoMessageValues;
  startAtPlaceholder: NoMessageValues;
  startAtRequired: NoMessageValues;
  startAtNotHere: NoMessageValues;
  startAtNotInBlueprintMode: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescription: NoMessageValues;
  profileSame: NoMessageValues;
  profileOrOverrides: NoMessageValues;
  overridesLabel: NoMessageValues;
  overridesRunFromDescription: NoMessageValues;
  overridesDescription: NoMessageValues;
  overridesRequired: NoMessageValues;
  overridesEmpty: NoMessageValues;
  addOverride: NoMessageValues;
  removeOverride: NoMessageValues;
  settingLabel: NoMessageValues;
  settingPlaceholder: NoMessageValues;
  valueLabel: NoMessageValues;
  valueOn: NoMessageValues;
  valueOff: NoMessageValues;
  keyRequired: NoMessageValues;
  keyNotAllowed: NoMessageValues;
  keyDuplicate: NoMessageValues;
  valueRequired: NoMessageValues;
  valueRatio: NoMessageValues;
  valueNumber: NoMessageValues;
  valueCount: NoMessageValues;
  valueBoolean: NoMessageValues;
  iconReview: NoMessageValues;
  iconRunFrom: NoMessageValues;
  iconOverride: NoMessageValues;
  iconNoReview: NoMessageValues;
  iconNoAction: NoMessageValues;
}>({
  outcomeQueue: {
    id: 'routing.ruleModal.outcomeQueue',
    defaultMessage: 'Send to a review queue',
    description: 'Outcome of a routing rule: the document is placed in a review queue.',
  },
  outcomeQueueDescription: {
    id: 'routing.ruleModal.outcomeQueueDescription',
    defaultMessage: 'The document waits in the queue until a review is completed.',
    description: 'Help under the outcome that places a document in a review queue.',
  },
  outcomeNoReview: {
    id: 'routing.ruleModal.outcomeNoReview',
    defaultMessage: 'No review',
    description: 'Outcome of a routing rule at the Review Routing step: the document is not reviewed.',
  },
  outcomeNoReviewDescription: {
    id: 'routing.ruleModal.outcomeNoReviewDescription',
    defaultMessage: 'Processing continues without a review.',
    description: 'Help under the outcome that leaves a document unreviewed.',
  },
  outcomeNoAction: {
    id: 'routing.outcome.noAction',
    defaultMessage: 'No action',
    description: 'Outcome of a routing rule in a table that runs after OCR, classification or policy rule validation: nothing happens.',
  },
  outcomeNoActionDescription: {
    id: 'routing.outcome.noActionDescription',
    defaultMessage: 'Processing continues.',
    description: 'Help under the No action outcome of a routing rule.',
  },
  outcomeRunFrom: {
    id: 'routing.outcome.runFrom',
    defaultMessage: 'Run again from a step',
    description: 'Outcome of a routing rule: this run ends and the document is processed again from a chosen step.',
  },
  outcomeRunFromDescription: {
    id: 'routing.outcome.runFromDescription',
    defaultMessage: 'This run ends. The document runs again from the step you choose, under another profile or with other settings.',
    description: 'Help under the Run again from a step outcome of a routing rule.',
  },
  outcomeOverride: {
    id: 'routing.outcome.override',
    defaultMessage: 'Override settings',
    description: 'Outcome of a routing rule: settings of the steps that have not run yet are changed for this run.',
  },
  outcomeOverrideDescription: {
    id: 'routing.outcome.overrideDescription',
    defaultMessage: 'Later steps of this run use the settings you enter.',
    description: 'Help under the Override settings outcome of a routing rule.',
  },
  kindNotHere: {
    id: 'routing.outcome.kindNotHere',
    defaultMessage: 'A table that runs here cannot take this outcome. Choose another, or change when the table runs.',
    description: 'Error under the outcome choice when the chosen outcome is not one the table can take where it runs.',
  },
  queuePlaceholder: {
    id: 'routing.ruleModal.queuePlaceholder',
    defaultMessage: 'Choose a queue',
    description: 'Placeholder of the list of review queues of an outcome.',
  },
  queueRequired: {
    id: 'routing.ruleModal.queueRequired',
    defaultMessage: 'Choose the queue the routing rule sends documents to.',
    description: 'Error under the queue list of an outcome that is a queue when none is chosen.',
  },
  queueEmpty: {
    id: 'routing.ruleModal.queueEmpty',
    defaultMessage: 'No review queues. Create one in Review Management.',
    description: 'Shown in the list of review queues of an outcome when there are none.',
  },
  startAtLabel: {
    id: 'routing.outcome.startAtLabel',
    defaultMessage: 'Start at',
    description: 'Label of the list of steps a document runs again from.',
  },
  startAtDescription: {
    id: 'routing.outcome.startAtDescription',
    defaultMessage: 'Choose the next step or an earlier one. The document keeps its id.',
    description: 'Help under the Start at list of the Run again from a step outcome.',
  },
  startAtPlaceholder: {
    id: 'routing.outcome.startAtPlaceholder',
    defaultMessage: 'Choose a step',
    description: 'Placeholder of the Start at list of the Run again from a step outcome.',
  },
  startAtRequired: {
    id: 'routing.outcome.startAtRequired',
    defaultMessage: 'Choose the step the document runs again from.',
    description: 'Error under the Start at list when no step is chosen.',
  },
  startAtNotHere: {
    id: 'routing.outcome.startAtNotHere',
    defaultMessage: 'A table that runs here cannot start this step. Choose the next step or an earlier one.',
    description: 'Error under the Start at list when the chosen step comes after the step that runs next.',
  },
  startAtNotInBlueprintMode: {
    id: 'routing.outcome.startAtNotInBlueprintMode',
    defaultMessage: 'This profile uses Blueprint mode, which runs a document again from policy rule validation only.',
    description:
      'Error under the Start at list of the Run again from a step outcome, in a profile that uses Blueprint mode, when the chosen step is classification, extraction or assessment.',
  },
  profileLabel: {
    id: 'routing.outcome.profileLabel',
    defaultMessage: 'Profile',
    description: 'Label of the list of configuration profiles a document runs again under.',
  },
  profileDescription: {
    id: 'routing.outcome.profileDescription',
    defaultMessage: 'The configuration profile the document runs again under.',
    description: 'Help under the Profile list of the Run again from a step outcome.',
  },
  profileSame: {
    id: 'routing.outcome.profileSame',
    defaultMessage: 'This profile',
    description: 'Option of the Profile list: the document runs again under the profile being edited.',
  },
  profileOrOverrides: {
    id: 'routing.outcome.profileOrOverrides',
    defaultMessage: 'Choose another profile, or add a setting to override.',
    description: 'Error under the Profile list when the Run again from a step outcome names neither another profile nor a setting.',
  },
  overridesLabel: {
    id: 'routing.outcome.overridesLabel',
    defaultMessage: 'Settings to override',
    description: 'Label of the list of configuration settings, and their values, that an outcome changes.',
  },
  overridesRunFromDescription: {
    id: 'routing.outcome.overridesRunFromDescription',
    defaultMessage: 'The new run uses these values. Settings of the steps it runs are offered.',
    description: 'Help under the Settings to override list of the Run again from a step outcome.',
  },
  overridesDescription: {
    id: 'routing.outcome.overridesDescription',
    defaultMessage: 'Settings of the steps that have not run yet are offered.',
    description: 'Help under the Settings to override list of the Override settings outcome.',
  },
  overridesRequired: {
    id: 'routing.outcome.overridesRequired',
    defaultMessage: 'Add a setting to override.',
    description: 'Error under the Settings to override list of the Override settings outcome when it has none.',
  },
  overridesEmpty: {
    id: 'routing.outcome.overridesEmpty',
    defaultMessage: 'No settings to override.',
    description: 'Shown in place of the Settings to override list when it has none.',
  },
  addOverride: {
    id: 'routing.outcome.addOverride',
    defaultMessage: 'Add setting',
    description: 'Button under the Settings to override list that adds a row.',
  },
  removeOverride: {
    id: 'routing.outcome.removeOverride',
    defaultMessage: 'Remove',
    description: 'Button beside a row of the Settings to override list that removes it.',
  },
  settingLabel: {
    id: 'routing.outcome.settingLabel',
    defaultMessage: 'Setting',
    description: 'Column label of the Settings to override list: the configuration setting, by its key.',
  },
  settingPlaceholder: {
    id: 'routing.outcome.settingPlaceholder',
    defaultMessage: 'Choose a setting',
    description: 'Placeholder of the setting list of a row of the Settings to override list.',
  },
  valueLabel: {
    id: 'routing.outcome.valueLabel',
    defaultMessage: 'Value',
    description: 'Column label of the Settings to override list: the value the setting takes.',
  },
  valueOn: {
    id: 'routing.outcome.valueOn',
    defaultMessage: 'On',
    description: 'Value of a setting that switches a step on or off, in the Settings to override list: on.',
  },
  valueOff: {
    id: 'routing.outcome.valueOff',
    defaultMessage: 'Off',
    description: 'Value of a setting that switches a step on or off, in the Settings to override list: off.',
  },
  keyRequired: {
    id: 'routing.outcome.keyRequired',
    defaultMessage: 'Choose a setting.',
    description: 'Error under a row of the Settings to override list that has no setting.',
  },
  keyNotAllowed: {
    id: 'routing.outcome.keyNotAllowed',
    defaultMessage: 'This setting cannot be overridden here.',
    description: 'Error under a setting of the Settings to override list that is not offered for this outcome.',
  },
  keyDuplicate: {
    id: 'routing.outcome.keyDuplicate',
    defaultMessage: 'This setting is already in the list.',
    description: 'Error under a setting that appears twice in the Settings to override list.',
  },
  valueRequired: {
    id: 'routing.outcome.valueRequired',
    defaultMessage: 'Enter a value.',
    description: 'Error under an empty value in the Settings to override list.',
  },
  valueRatio: {
    id: 'routing.outcome.valueRatio',
    defaultMessage: 'Enter a number from 0 to 1.',
    description: 'Error under the value of a temperature or top_p setting that is not a number from 0 to 1.',
  },
  valueNumber: {
    id: 'routing.outcome.valueNumber',
    defaultMessage: 'Enter a number of 0 or more.',
    description: 'Error under the value of a top_k setting that is not a number of 0 or more.',
  },
  valueCount: {
    id: 'routing.outcome.valueCount',
    defaultMessage: 'Enter a whole number of 1 or more.',
    description: 'Error under the value of a max_tokens setting that is not a whole number of 1 or more.',
  },
  iconReview: {
    id: 'routing.outcome.iconReview',
    defaultMessage: 'Human review',
    description: 'Accessible name of the people icon before an outcome that sends a document to a review queue.',
  },
  iconRunFrom: {
    id: 'routing.outcome.iconRunFrom',
    defaultMessage: 'Processed again',
    description: 'Accessible name of the arrow icon before an outcome that runs the document again from a step.',
  },
  iconOverride: {
    id: 'routing.outcome.iconOverride',
    defaultMessage: 'Settings changed',
    description: 'Accessible name of the settings icon before an outcome that overrides settings of later steps.',
  },
  iconNoReview: {
    id: 'routing.outcome.iconNoReview',
    defaultMessage: 'No review',
    description: 'Accessible name of the neutral mark before an outcome, at the Review Routing step, that leaves a document unreviewed.',
  },
  iconNoAction: {
    id: 'routing.outcome.iconNoAction',
    defaultMessage: 'No action',
    description: 'Accessible name of the neutral mark before an outcome that does nothing.',
  },
  valueBoolean: {
    id: 'routing.outcome.valueBoolean',
    defaultMessage: 'Choose On or Off.',
    description: 'Error under the value of a setting that switches a step on or off, when it is neither.',
  },
});

/** A review queue an outcome can send documents to. */
export interface QueueChoice {
  id: string;
  name: string;
}

const KIND_LABELS: Record<OutcomeKind, [MessageDescriptor, MessageDescriptor]> = {
  queue: [messages.outcomeQueue, messages.outcomeQueueDescription],
  no_review: [messages.outcomeNoReview, messages.outcomeNoReviewDescription],
  run_from: [messages.outcomeRunFrom, messages.outcomeRunFromDescription],
  override: [messages.outcomeOverride, messages.outcomeOverrideDescription],
};

const START_AT_PROBLEMS: Record<NonNullable<OutcomeProblems['startAt']>, MessageDescriptor> = {
  required: messages.startAtRequired,
  notHere: messages.startAtNotHere,
  notInBlueprintMode: messages.startAtNotInBlueprintMode,
};

const ROW_KEY_PROBLEMS: Record<NonNullable<OverrideRowProblems['key']>, MessageDescriptor> = {
  required: messages.keyRequired,
  notAllowed: messages.keyNotAllowed,
  duplicate: messages.keyDuplicate,
};

const VALUE_PROBLEMS: Record<Exclude<OverrideValueProblem, 'hookOnly'>, MessageDescriptor> = {
  required: messages.valueRequired,
  ratio: messages.valueRatio,
  number: messages.valueNumber,
  count: messages.valueCount,
  boolean: messages.valueBoolean,
};

const LAMBDA_HOOK_OPTION: SelectProps.Option = { value: HOOK_ONLY_POLICY.lambdaHookModel, label: HOOK_ONLY_POLICY.lambdaHookModel };

/** The mark of each kind of outcome: people for review, an arrow back for a new run, settings for an override. */
const OUTCOME_ICONS: Record<OutcomeKind, IconProps.Name> = {
  queue: 'group',
  run_from: 'undo',
  override: 'settings',
  no_review: 'subtract-minus',
};

const iconLabel = (kind: OutcomeKind, stage: string): MessageDescriptor => {
  if (kind === 'queue') return messages.iconReview;
  if (kind === 'run_from') return messages.iconRunFrom;
  if (kind === 'override') return messages.iconOverride;
  return isHookStage(stage) ? messages.iconNoAction : messages.iconNoReview;
};

/**
 * The mark of an outcome, shown before its text. `decorative` hides it from assistive
 * technology where the text beside it already names the kind (the outcome choice).
 */
export const OutcomeIcon = ({
  kind,
  stage = REVIEW_ROUTING_STAGE,
  decorative = false,
}: {
  kind: OutcomeKind;
  stage?: string;
  decorative?: boolean;
}): React.JSX.Element => {
  const intl = useIntl();
  return (
    <Box display="inline-block" margin={{ right: 'xxs' }} data-testid={`outcome-icon-${kind}`}>
      <Icon name={OUTCOME_ICONS[kind]} ariaLabel={decorative ? undefined : intl.formatMessage(iconLabel(kind, stage))} />
    </Box>
  );
};

/** The label of an outcome, as the editor offers it at a stage: "No action" at a hook point. */
export const outcomeKindMessage = (kind: OutcomeKind, stage: string = REVIEW_ROUTING_STAGE): MessageDescriptor =>
  kind === 'no_review' && isHookStage(stage) ? messages.outcomeNoAction : KIND_LABELS[kind][0];

/** How an outcome is worded after its mark, in the rules table and in a routing test's answer. */
const summaryMessages = defineMessages<{
  queue: { readonly queue: string };
  notReviewed: NoMessageValues;
  runFrom: { readonly step: string };
  runFromProfile: { readonly step: string; readonly profile: string };
  override: { readonly settings: string };
}>({
  queue: {
    id: 'routing.layout.outcomeQueue',
    defaultMessage: 'Review queue: {queue}',
    description: 'Outcome of a routing rule in the table: the review queue a matching document goes to. {queue} is the name of the queue.',
  },
  notReviewed: {
    id: 'routing.layout.notReviewed',
    defaultMessage: 'Not reviewed',
    description: 'Outcome of a routing rule in the table: a matching document is not reviewed.',
  },
  runFrom: {
    id: 'routing.table.outcomeRunFrom',
    defaultMessage: 'Run again from {step}',
    description:
      'Outcome of a routing rule in the table, and the decision of a routing test: the document runs again from a step. {step} is the name of the step.',
  },
  runFromProfile: {
    id: 'routing.table.outcomeRunFromProfile',
    defaultMessage: 'Run again from {step} under {profile}',
    description:
      'Outcome of a routing rule in the table, and the decision of a routing test: the document runs again from a step under another profile. {step} is the name of the step, {profile} the name of the profile.',
  },
  override: {
    id: 'routing.table.outcomeOverride',
    defaultMessage: 'Override {settings}',
    description:
      'Outcome of a routing rule in the table or of a routing test, or a second line of a Run again outcome: the settings it changes. {settings} is the list of their keys.',
  },
});

/**
 * An outcome as the rules table shows it: its mark, then its text. A new run that
 * overrides settings lists their keys on a second line. Keys only: the values are in the
 * routing rule.
 */
export const OutcomeSummary = ({
  outcome,
  stage = REVIEW_ROUTING_STAGE,
  queueName,
}: {
  outcome: OutcomeDraft;
  stage?: string;
  /** The name of a queue, for display; the id when the queue is not known. */
  queueName: (queueId: string) => string;
}): React.JSX.Element => {
  const intl = useIntl();
  const settings = intl.formatList(
    outcome.overrides.map((row) => row.key),
    { type: 'conjunction' },
  );
  const stepLabel = (step: string): string => {
    const message = stepMessage(step);
    return message ? intl.formatMessage(message) : step;
  };
  const text = (): string => {
    if (outcome.kind === 'queue') return intl.formatMessage(summaryMessages.queue, { queue: queueName(outcome.queue) });
    if (outcome.kind === 'override') return intl.formatMessage(summaryMessages.override, { settings });
    if (outcome.kind === 'run_from') {
      const step = stepLabel(outcome.startAt);
      return outcome.profile
        ? intl.formatMessage(summaryMessages.runFromProfile, { step, profile: outcome.profile })
        : intl.formatMessage(summaryMessages.runFrom, { step });
    }
    return stage === REVIEW_ROUTING_STAGE
      ? intl.formatMessage(summaryMessages.notReviewed)
      : intl.formatMessage(outcomeKindMessage('no_review', stage));
  };
  return (
    <SpaceBetween size="xxxs">
      <span>
        <OutcomeIcon kind={outcome.kind} stage={stage} />
        {text()}
      </span>
      {outcome.kind === 'run_from' && outcome.overrides.length > 0 && (
        <Box color="text-body-secondary">{intl.formatMessage(summaryMessages.override, { settings })}</Box>
      )}
    </SpaceBetween>
  );
};

const outcomeKindDescription = (kind: OutcomeKind, stage: string): MessageDescriptor =>
  kind === 'no_review' && isHookStage(stage) ? messages.outcomeNoActionDescription : KIND_LABELS[kind][1];

interface RoutingOutcomeEditorProps {
  value: OutcomeDraft;
  onChange: (draft: OutcomeDraft) => void;
  /** The outcomes offered, in order. One the value holds that is not offered is shown too. */
  kinds: readonly OutcomeKind[];
  /** The stage of the table: it decides the start steps and the settings offered. */
  stage?: string;
  /** True when the profile uses Blueprint mode, which runs a document again from fewer steps. */
  blueprintMode?: boolean;
  problems: OutcomeProblems;
  /** Show the problems (after a save was tried, or at once for an outcome edited in place). */
  showProblems: boolean;
  /** The label of the outcome choice, and of the queue list. */
  label: string;
  description?: string;
  queueLabel: string;
  /** Show the help line of each outcome. */
  kindDescriptions?: boolean;
  queues: readonly QueueChoice[];
  /** The configuration profiles a document can run again under. */
  profiles?: readonly string[];
  /** The profile being edited; it is offered as "This profile". */
  currentProfile?: string;
  readOnly?: boolean;
}

const RoutingOutcomeEditor = ({
  value,
  onChange,
  kinds,
  stage = REVIEW_ROUTING_STAGE,
  blueprintMode = false,
  problems,
  showProblems,
  label,
  description,
  queueLabel,
  kindDescriptions = true,
  queues,
  profiles = [],
  currentProfile,
  readOnly = false,
}: RoutingOutcomeEditorProps): React.JSX.Element => {
  const intl = useIntl();
  const hookOnly = useEditedProfileHookOnly();

  const shown = <T,>(problem: T | undefined): T | undefined => (showProblems ? problem : undefined);
  const set = (change: Partial<OutcomeDraft>): void => onChange({ ...value, ...change });
  const setRow = (index: number, change: Partial<OverrideRow>): void =>
    set({ overrides: value.overrides.map((row, position) => (position === index ? { ...row, ...change } : row)) });

  const offered = kinds.includes(value.kind) ? kinds : [...kinds, value.kind];
  const kindItems: RadioGroupProps.RadioButtonDefinition[] = offered.map((kind) => ({
    value: kind,
    label: (
      <span>
        <OutcomeIcon kind={kind} stage={stage} decorative />
        {intl.formatMessage(outcomeKindMessage(kind, stage))}
      </span>
    ),
    description: kindDescriptions ? intl.formatMessage(outcomeKindDescription(kind, stage)) : undefined,
  }));

  const queueOptions: SelectProps.Option[] = [
    // A queue the outcome names that the list does not have stays choosable, so opening
    // the outcome does not silently change it.
    ...(value.queue && !queues.some((queue) => queue.id === value.queue) ? [{ value: value.queue, label: value.queue }] : []),
    ...queues.map((queue) => ({ value: queue.id, label: queue.name || queue.id, description: queue.name ? queue.id : undefined })),
  ];

  const stepLabel = (step: string): string => {
    const message = stepMessage(step);
    return message ? intl.formatMessage(message) : step;
  };
  const startSteps = startStepsFor(stage, blueprintMode);
  const startAtProblem = shown(problems.startAt);
  const startOptions: SelectProps.Option[] = [
    ...startSteps.map((step) => ({ value: step, label: stepLabel(step) })),
    ...(value.startAt && !startSteps.includes(value.startAt) ? [{ value: value.startAt, label: stepLabel(value.startAt) }] : []),
  ];

  const profileOptions: SelectProps.Option[] = [
    { value: '', label: intl.formatMessage(messages.profileSame) },
    // By name, as a list of 20 profiles is read; the profile list arrives in no order.
    ...profiles
      .filter((profile) => profile !== currentProfile)
      .sort((a, b) => a.localeCompare(b, intl.locale))
      .map((profile) => ({ value: profile, label: profile })),
    ...(value.profile && !profiles.includes(value.profile) ? [{ value: value.profile, label: value.profile }] : []),
  ];

  const allowed = overrideKeysFor(value, stage);
  const settingOptions = (current: string): SelectProps.Options => {
    const groups = [...new Set(allowed.map((entry) => entry.step))].map((step) => ({
      label: stepLabel(step),
      options: allowed.filter((entry) => entry.step === step).map((entry) => ({ value: entry.key, label: entry.key })),
    }));
    // A setting the row names that is not offered stays choosable, flagged by its error.
    return current && !allowed.some((entry) => entry.key === current) ? [{ value: current, label: current }, ...groups] : groups;
  };
  const booleanOptions: SelectProps.Option[] = [
    { value: 'true', label: intl.formatMessage(messages.valueOn) },
    { value: 'false', label: intl.formatMessage(messages.valueOff) },
  ];
  // Only LambdaHook is offered for a model of a hook-only profile. Another model the row
  // names stays shown, flagged by its error.
  const hookOnlyOptions = (current: string): SelectProps.Option[] =>
    current && current !== HOOK_ONLY_POLICY.lambdaHookModel
      ? [{ value: current, label: current }, LAMBDA_HOOK_OPTION]
      : [LAMBDA_HOOK_OPTION];
  const selected = (options: SelectProps.Options, current: string): SelectProps.Option | null =>
    options.flatMap((option) => ('options' in option ? option.options : [option])).find((option) => option.value === current) ?? null;

  const keyProblem = (index: number): string | undefined => {
    const problem = shown(problems.rows[index]?.key);
    return problem ? intl.formatMessage(ROW_KEY_PROBLEMS[problem]) : undefined;
  };
  const valueProblem = (index: number): string | undefined => {
    const problem = shown(problems.rows[index]?.value);
    if (problem === 'hookOnly') return intl.formatMessage(hookOnlyFieldMessages.valueNotAllowed, { value: value.overrides[index].value });
    return problem ? intl.formatMessage(VALUE_PROBLEMS[problem]) : undefined;
  };

  const overridesField = (
    <FormField
      label={intl.formatMessage(messages.overridesLabel)}
      description={intl.formatMessage(value.kind === 'run_from' ? messages.overridesRunFromDescription : messages.overridesDescription)}
      errorText={shown(problems.overrides) ? intl.formatMessage(messages.overridesRequired) : undefined}
      stretch
    >
      <AttributeEditor<OverrideRow>
        items={value.overrides}
        addButtonText={intl.formatMessage(messages.addOverride)}
        removeButtonText={intl.formatMessage(messages.removeOverride)}
        empty={intl.formatMessage(messages.overridesEmpty)}
        hideAddButton={readOnly}
        isItemRemovable={() => !readOnly}
        onAddButtonClick={() => set({ overrides: [...value.overrides, { key: '', value: '' }] })}
        onRemoveButtonClick={({ detail }) => set({ overrides: value.overrides.filter((_row, index) => index !== detail.itemIndex) })}
        definition={[
          {
            label: intl.formatMessage(messages.settingLabel),
            errorText: (_row, index) => keyProblem(index),
            control: (row, index) => {
              const options = settingOptions(row.key);
              return (
                <Select
                  selectedOption={selected(options, row.key)}
                  options={options}
                  readOnly={readOnly}
                  filteringType="auto"
                  placeholder={intl.formatMessage(messages.settingPlaceholder)}
                  ariaLabel={intl.formatMessage(messages.settingLabel)}
                  onChange={({ detail }) => setRow(index, { key: detail.selectedOption.value ?? '' })}
                />
              );
            },
          },
          {
            label: intl.formatMessage(messages.valueLabel),
            errorText: (_row, index) => valueProblem(index),
            control: (row, index) => {
              let options: SelectProps.Option[] | null = null;
              if (overrideKey(row.key)?.kind === 'boolean') options = booleanOptions;
              else if (overrideIsHookOnly(value, row.key, { hookOnly, name: currentProfile })) options = hookOnlyOptions(row.value);
              return options ? (
                <Select
                  selectedOption={selected(options, row.value)}
                  options={options}
                  readOnly={readOnly}
                  ariaLabel={intl.formatMessage(messages.valueLabel)}
                  onChange={({ detail }) => setRow(index, { value: detail.selectedOption.value ?? '' })}
                />
              ) : (
                <Input
                  value={row.value}
                  readOnly={readOnly}
                  ariaLabel={intl.formatMessage(messages.valueLabel)}
                  onChange={({ detail }) => setRow(index, { value: detail.value })}
                />
              );
            },
          },
        ]}
      />
    </FormField>
  );

  return (
    <SpaceBetween size="m">
      <FormField
        label={label}
        description={description}
        errorText={shown(problems.kind) ? intl.formatMessage(messages.kindNotHere) : undefined}
      >
        <RadioGroup
          value={value.kind}
          readOnly={readOnly}
          items={kindItems}
          onChange={({ detail }) => set({ kind: detail.value as OutcomeKind })}
        />
      </FormField>
      {value.kind === 'queue' && (
        <FormField label={queueLabel} errorText={shown(problems.queue) ? intl.formatMessage(messages.queueRequired) : undefined}>
          <Select
            selectedOption={queueOptions.find((option) => option.value === value.queue) ?? null}
            options={queueOptions}
            readOnly={readOnly}
            placeholder={intl.formatMessage(messages.queuePlaceholder)}
            empty={intl.formatMessage(messages.queueEmpty)}
            onChange={({ detail }) => set({ queue: detail.selectedOption.value ?? '' })}
          />
        </FormField>
      )}
      {value.kind === 'run_from' && (
        <>
          <FormField
            label={intl.formatMessage(messages.startAtLabel)}
            description={intl.formatMessage(messages.startAtDescription)}
            errorText={startAtProblem ? intl.formatMessage(START_AT_PROBLEMS[startAtProblem]) : undefined}
          >
            <Select
              selectedOption={selected(startOptions, value.startAt)}
              options={startOptions}
              readOnly={readOnly}
              placeholder={intl.formatMessage(messages.startAtPlaceholder)}
              onChange={({ detail }) => set({ startAt: detail.selectedOption.value ?? '' })}
            />
          </FormField>
          <FormField
            label={intl.formatMessage(messages.profileLabel)}
            description={intl.formatMessage(messages.profileDescription)}
            errorText={shown(problems.target) ? intl.formatMessage(messages.profileOrOverrides) : undefined}
          >
            <Select
              selectedOption={selected(profileOptions, value.profile)}
              options={profileOptions}
              readOnly={readOnly}
              filteringType="auto"
              onChange={({ detail }) => set({ profile: detail.selectedOption.value ?? '' })}
            />
          </FormField>
          {overridesField}
        </>
      )}
      {value.kind === 'override' && overridesField}
    </SpaceBetween>
  );
};

export default RoutingOutcomeEditor;
