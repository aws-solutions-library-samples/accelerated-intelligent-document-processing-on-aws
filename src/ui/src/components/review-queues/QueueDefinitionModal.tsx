// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Review Studio › Review Management: edit one system-wide production queue — its name,
// priority, reminder time limit, enabled switch and eligible Annotators — or a Test
// Studio queue's settings (the same, less the id, name and switch, which a test set
// doesn't have: its documents come from the set, not from the pipeline). Queues have
// no confidence threshold: the routing rules of a configuration profile decide which
// queue a document goes to, and name the queue by its id. With no queue the dialog
// creates one: Review Management opens it that way from its Create queue button. A
// production queue's reason lists, one per review result, are edited here with the
// shared ReasonListEditor: accepted reasons and reroute reasons (each with a stable key
// that routing rules test, and for a reroute the target it sends the document to), and
// reject and release reasons. A Test Studio queue has release reasons only. Each reason
// list has an info popover (InfoPopover) beside its label: when a reviewer is asked for a
// reason, how its key is used, and the key rules. A production queue's Questionnaire tab
// (QuestionnaireEditor) edits its questions and what its items show; a changed
// questionnaire is saved as its next version, and one left as it was is not sent. Until a
// queue's questionnaire is first saved, its checklist is sent back as it is.
//
// A save sends back the version of the definition the form was filled from. If another
// Admin saved the queue in the meantime the API refuses it (QUEUE_CHANGED) rather than
// overwriting their change; the dialog then says so and offers to reload the queue.
import React, { useEffect, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';
import type { MultiselectProps } from '@cloudscape-design/components';
import {
  Alert,
  Box,
  Button,
  ColumnLayout,
  Form,
  FormField,
  Input,
  Modal,
  Multiselect,
  SpaceBetween,
  Tabs,
  Textarea,
  Toggle,
} from '@cloudscape-design/components';

import InfoPopover from '../common/InfoPopover';
import ReasonListEditor, { keyedReasonItems, plainReasonItems, reasonListErrors, type ReasonListItem } from '../common/ReasonListEditor';

import type { ReviewQueueDefinition, ReviewQueueDefinitionInput } from '../../graphql/generated/operation-types';
import { describeApiError, extractGraphQLErrorMessage } from '../../hooks/utils/graphql-error';
import {
  documentPagesMode,
  extractedDataMode,
  parseQuestionnaire,
  type DocumentPagesMode,
  type ExtractedDataMode,
} from '../questionnaire/questionnaire';
import {
  draftFromQuestionnaire,
  draftProblems,
  draftSignature,
  toQuestionnaireInput,
  type DraftQuestion,
} from '../questionnaire/questionnaire-draft';
import QuestionnaireEditor from '../questionnaire/QuestionnaireEditor';
import { reviewErrorCode } from './review-api';
import { createReviewQueue, listReviewQueues, updateReviewQueue, updateTestSetQueue } from './reviewer-assignment';

/** A Test Studio queue (one test set) whose settings are edited. */
export interface TestSetQueueTarget {
  testSetId: string;
  name: string;
  description?: string | null;
  priority?: number | null;
  claimLeaseMinutes?: number | null;
  eligibleAnnotators?: readonly string[] | null;
  checklist?: readonly string[] | null;
  releaseReasons?: readonly string[] | null;
}

/** The backend's queue id rule. */
export const QUEUE_ID_PATTERN = /^[a-z0-9][a-z0-9_.-]{0,63}$/;
const DEFAULT_TIME_LIMIT_MINUTES = 60;
const MAX_TIME_LIMIT_MINUTES = 10080;
/** A queue's priority range, as the server holds it (`QueueDefinition.priority`). */
const MIN_PRIORITY = 0;
const MAX_PRIORITY = 100;

/** True when the API refused a save because the queue changed after it was read. */
export const isQueueChangedError = (err: unknown): boolean => /\bQUEUE_CHANGED\b/.test(extractGraphQLErrorMessage(err));

type Max = { readonly max: number };
type Name = { readonly name: string };

const messages = defineMessages<{
  goneQueue: NoMessageValues;
  reloadQueueAction: NoMessageValues;
  saveSettingsAction: NoMessageValues;
  createQueueAction: NoMessageValues;
  saveQueueAction: NoMessageValues;
  idRule: NoMessageValues;
  idTaken: NoMessageValues;
  nameRequired: NoMessageValues;
  priorityWhole: NoMessageValues;
  timeLimitRange: Max;
  createTitle: NoMessageValues;
  settingsTitle: Name;
  cancel: NoMessageValues;
  create: NoMessageValues;
  save: NoMessageValues;
  changedTitle: NoMessageValues;
  reload: NoMessageValues;
  changedBody: NoMessageValues;
  defaultQueueNote: NoMessageValues;
  testSetNote: Name;
  idLabel: NoMessageValues;
  idDescription: NoMessageValues;
  idConstraint: NoMessageValues;
  example: { readonly example: string };
  nameExample: NoMessageValues;
  nameLabel: NoMessageValues;
  nameDescription: NoMessageValues;
  priorityLabel: NoMessageValues;
  priorityDescription: NoMessageValues;
  priorityConstraint: NoMessageValues;
  timeLimitLabel: NoMessageValues;
  timeLimitDescription: NoMessageValues;
  timeLimitConstraint: Max;
  enabledLabel: NoMessageValues;
  enabledDescription: NoMessageValues;
  enabledConstraint: NoMessageValues;
  enabledDefaultConstraint: NoMessageValues;
  enabledOn: NoMessageValues;
  enabledOff: NoMessageValues;
  descriptionLabel: NoMessageValues;
  releaseReasonsLabel: NoMessageValues;
  releaseReasonsDescription: NoMessageValues;
  releaseReasonsInfo: NoMessageValues;
  releaseReasonsInfoLabel: NoMessageValues;
  defaultReasonsConstraint: NoMessageValues;
  rejectReasonsLabel: NoMessageValues;
  rejectReasonsDescription: NoMessageValues;
  rejectReasonsInfo: NoMessageValues;
  rejectReasonsInfoLabel: NoMessageValues;
  acceptedReasonsLabel: NoMessageValues;
  acceptedReasonsDescription: NoMessageValues;
  acceptedReasonsInfo: NoMessageValues;
  acceptedReasonsInfoLabel: NoMessageValues;
  reroutedReasonsLabel: NoMessageValues;
  reroutedReasonsDescription: NoMessageValues;
  reroutedReasonsInfo: NoMessageValues;
  reroutedReasonsInfoLabel: NoMessageValues;
  defaultReasonsApply: NoMessageValues;
  annotatorsLabel: NoMessageValues;
  annotatorsTestSetDescription: NoMessageValues;
  annotatorsProductionDescription: NoMessageValues;
  annotatorsLoading: NoMessageValues;
  annotatorsPlaceholder: NoMessageValues;
  annotatorsAddPlaceholder: NoMessageValues;
  annotatorRemove: { readonly email: string };
  annotatorsEmpty: NoMessageValues;
  generalTab: NoMessageValues;
  questionnaireTab: NoMessageValues;
  finishQuestion: NoMessageValues;
  fixQuestions: NoMessageValues;
  questionnaireRefused: { readonly reason: string };
}>({
  goneQueue: {
    id: 'reviewQueues.queueSettings.goneQueue',
    defaultMessage: 'This queue no longer exists. It may have been deleted. Close this dialog.',
    description: "Error in the Queue Settings dialog's changed-queue warning when Reload queue finds the queue gone.",
  },
  reloadQueueAction: {
    id: 'reviewQueues.queueSettings.reloadQueueAction',
    defaultMessage: 'reload the queue',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when Reload queue, in the Queue Settings dialog, cannot read the queue.',
  },
  saveSettingsAction: {
    id: 'reviewQueues.queueSettings.saveSettingsAction',
    defaultMessage: 'save the queue settings',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when the settings of a Test Studio queue cannot be saved.',
  },
  createQueueAction: {
    id: 'reviewQueues.queueSettings.createQueueAction',
    defaultMessage: 'create the queue',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when a new production queue cannot be created.',
  },
  saveQueueAction: {
    id: 'reviewQueues.queueSettings.saveQueueAction',
    defaultMessage: 'save the queue',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when the settings of a production queue cannot be saved.',
  },
  idRule: {
    id: 'reviewQueues.queueSettings.idRule',
    defaultMessage: 'Lowercase letters, digits, ".", "_" and "-", starting with a letter or digit (up to 64 characters).',
    description:
      'Error under the Queue id field when the id breaks the rule. The three quoted characters are the only punctuation an id may hold: keep them as they are.',
  },
  idTaken: {
    id: 'reviewQueues.queueSettings.idTaken',
    defaultMessage: 'A queue with this id already exists.',
    description: 'Error under the Queue id field when another queue already has that id.',
  },
  nameRequired: {
    id: 'reviewQueues.queueSettings.nameRequired',
    defaultMessage: 'Enter a name.',
    description: 'Error under the Name field of the Queue Settings dialog when it is empty.',
  },
  priorityWhole: {
    id: 'reviewQueues.queueSettings.priorityWhole',
    defaultMessage: 'Enter a whole number from 0 to 100.',
    description: 'Error under the Priority field of the Queue Settings dialog when it is not a whole number from 0 to 100.',
  },
  timeLimitRange: {
    id: 'reviewQueues.queueSettings.timeLimitRange',
    defaultMessage: 'Enter a whole number of minutes from 1 to {max}.',
    description: 'Error under the Time limit field of the Queue Settings dialog. {max} is the longest time limit allowed, in minutes.',
  },
  createTitle: {
    id: 'reviewQueues.queueSettings.createTitle',
    defaultMessage: 'Create Queue',
    description: 'Title of the queue dialog when it creates a production review queue.',
  },
  settingsTitle: {
    id: 'reviewQueues.queueSettings.settingsTitle',
    defaultMessage: 'Queue Settings: {name}',
    description: "Title of the Queue Settings dialog. {name} is the queue's or the test set's name, as stored.",
  },
  cancel: {
    id: 'reviewQueues.queueSettings.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Queue Settings dialog that closes it without saving.',
  },
  create: {
    id: 'reviewQueues.queueSettings.create',
    defaultMessage: 'Create',
    description: 'Button of the queue dialog that creates the queue.',
  },
  save: {
    id: 'reviewQueues.queueSettings.save',
    defaultMessage: 'Save',
    description: "Button of the Queue Settings dialog that saves the queue's settings.",
  },
  changedTitle: {
    id: 'reviewQueues.queueSettings.changed.title',
    defaultMessage: 'This queue was changed by someone else',
    description: 'Header of the warning in the Queue Settings dialog when a save was refused because another Admin saved the queue first.',
  },
  reload: {
    id: 'reviewQueues.queueSettings.changed.reload',
    defaultMessage: 'Reload queue',
    description: "Button of the Queue Settings dialog's changed-queue warning that fills the form from the queue as stored now.",
  },
  changedBody: {
    id: 'reviewQueues.queueSettings.changed.body',
    defaultMessage:
      'Another Admin saved this queue after you opened it, so your changes were not saved. Reload the queue to see its current settings, then make your changes again. Reloading replaces what you have entered here.',
    description: "Body of the Queue Settings dialog's changed-queue warning. Admin is a user role.",
  },
  defaultQueueNote: {
    id: 'reviewQueues.queueSettings.defaultQueueNote',
    defaultMessage:
      'The built-in routing rules send documents here, and so does a routing rule whose own queue is missing or disabled. Documents are held for review only while this queue is enabled.',
    description:
      "Note at the top of the Default queue's Settings dialog: which documents the routing rules of a configuration profile send to this queue.",
  },
  testSetNote: {
    id: 'reviewQueues.queueSettings.testSetNote',
    defaultMessage: 'This Test Studio queue is the test set {name}; its documents come from the set.',
    description: "Note at the top of a Test Studio queue's Settings dialog. {name} is the test set's name, as stored.",
  },
  idLabel: {
    id: 'reviewQueues.queueSettings.id.label',
    defaultMessage: 'Queue id',
    description: "Label of the Queue Settings dialog's field for the queue's id.",
  },
  idDescription: {
    id: 'reviewQueues.queueSettings.id.description',
    defaultMessage: 'Used in links. It cannot be changed later.',
    description: 'Description of the Queue id field. Keep it to one short line.',
  },
  idConstraint: {
    id: 'reviewQueues.queueSettings.id.constraint',
    defaultMessage: 'Routing rules name the queue by this id.',
    description: 'Text under the Queue id field: the routing rules of a configuration profile send documents to a queue by its id.',
  },
  example: {
    id: 'reviewQueues.queueSettings.example',
    defaultMessage: 'e.g. {example}',
    description:
      'Placeholder of the Queue id and Name fields: an example of what to type. {example} is the example: for the id, an id shown as it is, so it stays a valid id; for the name, the translated example name.',
  },
  nameExample: {
    id: 'reviewQueues.queueSettings.nameExample',
    defaultMessage: 'High-value claims',
    description:
      'Example queue name inside the placeholder "e.g. {example}" of the Name field: a queue for claims of high value. A short name, not a sentence, with no final period.',
  },
  nameLabel: {
    id: 'reviewQueues.queueSettings.name.label',
    defaultMessage: 'Name',
    description: "Label of the Queue Settings dialog's field for the queue's name.",
  },
  nameDescription: {
    id: 'reviewQueues.queueSettings.name.description',
    defaultMessage: 'Shown to Admins and Annotators.',
    description: 'Description of the Name field. Admin and Annotator are user roles. Keep it to one short line.',
  },
  priorityLabel: {
    id: 'reviewQueues.queueSettings.priority.label',
    defaultMessage: 'Priority',
    description: "Label of the Queue Settings dialog's field for the queue's priority, a whole number.",
  },
  priorityDescription: {
    id: 'reviewQueues.queueSettings.priority.description',
    defaultMessage: 'Higher numbers are worked first.',
    description: 'Description of the Priority field. Keep it to one short line.',
  },
  priorityConstraint: {
    id: 'reviewQueues.queueSettings.priority.constraint',
    defaultMessage: 'A whole number from 0 to 100. For information: orders the queues and Next item.',
    description: 'Text under the Priority field. Next item is the label of a button.',
  },
  timeLimitLabel: {
    id: 'reviewQueues.queueSettings.timeLimit.label',
    defaultMessage: 'Time limit (minutes)',
    description: "Label of the Queue Settings dialog's field for how long an assigned item may wait before its Annotator is reminded.",
  },
  timeLimitDescription: {
    id: 'reviewQueues.queueSettings.timeLimit.description',
    defaultMessage: "When an assigned item's Annotator is reminded.",
    description: 'Description of the Time limit field. Annotator is a user role. Keep it to one short line.',
  },
  timeLimitConstraint: {
    id: 'reviewQueues.queueSettings.timeLimit.constraint',
    defaultMessage: "For information: one reminder is sent, and the item stays assigned (assignments don't expire). 1 to {max}.",
    description: 'Text under the Time limit field. {max} is the longest time limit allowed, in minutes.',
  },
  enabledLabel: {
    id: 'reviewQueues.queueSettings.enabled.label',
    defaultMessage: 'Enabled',
    description: "Label of the Queue Settings dialog's switch that turns a production queue on or off.",
  },
  enabledDescription: {
    id: 'reviewQueues.queueSettings.enabled.description',
    defaultMessage: 'When off, no documents are added to this queue.',
    description: 'Description of the Enabled switch. Keep it to one short line.',
  },
  enabledConstraint: {
    id: 'reviewQueues.queueSettings.enabled.constraint',
    defaultMessage: 'Documents a routing rule sends to a disabled queue go to the Default queue instead.',
    description: 'Text under the Enabled switch of a queue other than the Default queue. Default is the name of a queue.',
  },
  enabledDefaultConstraint: {
    id: 'reviewQueues.queueSettings.enabled.defaultConstraint',
    defaultMessage: 'While the Default queue is off, no document is held for review.',
    description: 'Text under the Enabled switch of the Default queue. Default is the name of a queue.',
  },
  enabledOn: {
    id: 'reviewQueues.queueSettings.enabled.on',
    defaultMessage: 'Enabled',
    description: 'Text beside the Enabled switch of the Queue Settings dialog when the switch is on.',
  },
  enabledOff: {
    id: 'reviewQueues.queueSettings.enabled.off',
    defaultMessage: 'Disabled',
    description: 'Text beside the Enabled switch of the Queue Settings dialog when the switch is off.',
  },
  descriptionLabel: {
    id: 'reviewQueues.queueSettings.description.label',
    defaultMessage: 'Description',
    description: "Label of the Queue Settings dialog's field for the queue's description.",
  },
  releaseReasonsLabel: {
    id: 'reviewQueues.queueSettings.skipReasons.label',
    defaultMessage: 'Release reasons',
    description:
      "Label of the Queue Settings dialog's list of the reasons a reviewer can give when handing an item back to its queue unfinished (Release).",
  },
  releaseReasonsDescription: {
    id: 'reviewQueues.queueSettings.skipReasons.description',
    defaultMessage: 'A reviewer who gives an item back unfinished (Release) chooses one; it is kept with the review result.',
    description: 'Description of the Release reasons list of the Queue Settings dialog.',
  },
  releaseReasonsInfo: {
    id: 'reviewQueues.queueSettings.skipReasons.info',
    defaultMessage:
      'A reviewer who gives an item back to its queue unfinished (Release) is asked to choose one of these reasons. The reason is kept with the review result.',
    description:
      'Info popover beside the Release reasons list of the Queue Settings dialog: when a reviewer is asked for a release reason and what happens to it. Release is the label of a button.',
  },
  releaseReasonsInfoLabel: {
    id: 'reviewQueues.queueSettings.skipReasons.infoLabel',
    defaultMessage: 'About release reasons',
    description: 'Screen-reader label of the info button beside the Release reasons list of the Queue Settings dialog.',
  },
  defaultReasonsConstraint: {
    id: 'reviewQueues.queueSettings.skipReasons.constraint',
    defaultMessage: 'Leave empty to use the default reasons.',
    description: 'Text under the Reject reasons and Release reasons lists when a queue is being created.',
  },
  rejectReasonsLabel: {
    id: 'reviewQueues.queueSettings.rejectReasons.label',
    defaultMessage: 'Reject reasons',
    description: "Label of the Queue Settings dialog's list of the reasons a reviewer can give when rejecting a document.",
  },
  rejectReasonsDescription: {
    id: 'reviewQueues.queueSettings.rejectReasons.description',
    defaultMessage: 'A reviewer who rejects a document chooses one; it is kept with the review result.',
    description: 'Description of the Reject reasons list of the Queue Settings dialog.',
  },
  rejectReasonsInfo: {
    id: 'reviewQueues.queueSettings.rejectReasons.info',
    defaultMessage: 'A reviewer who rejects a document is asked to choose one of these reasons. The reason is kept with the review result.',
    description:
      'Info popover beside the Reject reasons list of the Queue Settings dialog: when a reviewer is asked for a reject reason and what happens to it.',
  },
  rejectReasonsInfoLabel: {
    id: 'reviewQueues.queueSettings.rejectReasons.infoLabel',
    defaultMessage: 'About reject reasons',
    description: 'Screen-reader label of the info button beside the Reject reasons list of the Queue Settings dialog.',
  },
  acceptedReasonsLabel: {
    id: 'reviewQueues.queueSettings.acceptedReasons.label',
    defaultMessage: 'Accepted reasons',
    description: "Label of the Queue Settings dialog's list of the reasons a reviewer can give when completing a review.",
  },
  acceptedReasonsDescription: {
    id: 'reviewQueues.queueSettings.acceptedReasons.description',
    defaultMessage:
      'Optional. With reasons listed, a reviewer who completes a review chooses one. Routing rules can test its key as the review reason.',
    description: 'Description of the Accepted reasons list of the Queue Settings dialog.',
  },
  acceptedReasonsInfo: {
    id: 'reviewQueues.queueSettings.acceptedReasons.info',
    defaultMessage:
      'When this list has reasons, a reviewer who completes a review is asked to choose one. Routing rules test its key as review_reason. A key uses lowercase letters, digits and _, and is fixed once the queue is saved.',
    description:
      'Info popover beside the Accepted reasons list of the Queue Settings dialog. review_reason is the name of a routing rule input: keep it as it is. "_" is the underscore character, the only punctuation a key may hold.',
  },
  acceptedReasonsInfoLabel: {
    id: 'reviewQueues.queueSettings.acceptedReasons.infoLabel',
    defaultMessage: 'About accepted reasons',
    description: 'Screen-reader label of the info button beside the Accepted reasons list of the Queue Settings dialog.',
  },
  reroutedReasonsLabel: {
    id: 'reviewQueues.queueSettings.reroutedReasons.label',
    defaultMessage: 'Reroute reasons',
    description:
      "Label of the Queue Settings dialog's list of the reasons a reviewer can give to reroute a document to another queue or team on Complete.",
  },
  reroutedReasonsDescription: {
    id: 'reviewQueues.queueSettings.reroutedReasons.description',
    defaultMessage:
      'Optional. With reasons listed, a reviewer can reroute a document for one of them. Routing rules decide the queue from its key; the target tells downstream systems where it goes.',
    description: 'Description of the Reroute reasons list of the Queue Settings dialog.',
  },
  reroutedReasonsInfo: {
    id: 'reviewQueues.queueSettings.reroutedReasons.info',
    defaultMessage:
      'When this list has reasons, a reviewer can reroute a document on Complete by choosing one. Routing rules test its key as review_reason, and a routing rule decides the queue the document goes to. The target is data for downstream systems; it does not choose the queue. A key uses lowercase letters, digits and _, and is fixed once the queue is saved.',
    description:
      'Info popover beside the Reroute reasons list of the Queue Settings dialog. Complete is the label of a button. review_reason is the name of a routing rule input: keep it as it is. "_" is the underscore character, the only punctuation a key may hold.',
  },
  reroutedReasonsInfoLabel: {
    id: 'reviewQueues.queueSettings.reroutedReasons.infoLabel',
    defaultMessage: 'About reroute reasons',
    description: 'Screen-reader label of the info button beside the Reroute reasons list of the Queue Settings dialog.',
  },
  defaultReasonsApply: {
    id: 'reviewQueues.queueSettings.defaultReasonsApply',
    defaultMessage: 'No reasons: the default reasons apply.',
    description: 'Shown in place of the Reject reasons or Release reasons list of a new queue when it is left empty.',
  },
  annotatorsLabel: {
    id: 'reviewQueues.queueSettings.annotators.label',
    defaultMessage: 'Eligible Annotators',
    description: "Label of the Queue Settings dialog's field for the Annotators who work the queue. Annotator is a user role.",
  },
  annotatorsTestSetDescription: {
    id: 'reviewQueues.queueSettings.annotators.testSetDescription',
    defaultMessage:
      'The Annotators who work this queue: they see it in Home › Queues, claim its items and can be assigned them. Only the Annotators listed here work a Test Studio queue; Reviewers work Production queues only.',
    description:
      'Description of the Eligible Annotators field for a Test Studio queue. Annotator and Reviewer are user roles; Home › Queues is the navigation path to a page.',
  },
  annotatorsProductionDescription: {
    id: 'reviewQueues.queueSettings.annotators.productionDescription',
    defaultMessage:
      'The Annotators who work this queue: they see it in Home › Queues, claim its items and can be assigned them. Reviewers work every Production queue without being listed, and claim their own items.',
    description:
      'Description of the Eligible Annotators field for a production queue. Annotator and Reviewer are user roles; Home › Queues is the navigation path to a page.',
  },
  annotatorsLoading: {
    id: 'reviewQueues.queueSettings.annotators.loading',
    defaultMessage: 'Loading Annotators',
    description: 'Shown in the Eligible Annotators list while the Annotator users load.',
  },
  annotatorsPlaceholder: {
    id: 'reviewQueues.queueSettings.annotators.placeholder',
    defaultMessage: 'None (Admins and Reviewers only)',
    description: 'Placeholder of the Eligible Annotators list when no Annotator is chosen. Admin and Reviewer are user roles.',
  },
  annotatorsAddPlaceholder: {
    id: 'reviewQueues.queueSettings.annotators.addPlaceholder',
    defaultMessage: 'Add Annotators',
    description:
      'Placeholder of the Eligible Annotators list once at least one Annotator is chosen; the chosen Annotators are shown under the list. Annotator is a user role.',
  },
  annotatorRemove: {
    id: 'reviewQueues.queueSettings.annotators.remove',
    defaultMessage: 'Remove {email}',
    description:
      "Accessible name of the button that takes a chosen Annotator off the Eligible Annotators list. {email} is the Annotator's e-mail address.",
  },
  annotatorsEmpty: {
    id: 'reviewQueues.queueSettings.annotators.empty',
    defaultMessage: 'No Annotator users. Add one in User Management.',
    description: 'Shown in the Eligible Annotators list when there is no Annotator user. User Management is the name of a page.',
  },
  generalTab: {
    id: 'reviewQueues.queueSettings.tab.general',
    defaultMessage: 'General',
    description: "Tab of a production queue's Settings dialog with its name, priority, time limit, reasons and Annotators.",
  },
  questionnaireTab: {
    id: 'reviewQueues.queueSettings.tab.questionnaire',
    defaultMessage: 'Questionnaire',
    description: "Tab of a production queue's Settings dialog with its questionnaire and what its items show.",
  },
  finishQuestion: {
    id: 'reviewQueues.queueSettings.finishQuestion',
    defaultMessage: 'Add or cancel the question you are editing first, on the Questionnaire tab.',
    description:
      'Error of the Queue Settings dialog when Save is pressed while a question is open in the question editor. Questionnaire is the name of a tab.',
  },
  fixQuestions: {
    id: 'reviewQueues.queueSettings.fixQuestions',
    defaultMessage: 'Fix the questions marked on the Questionnaire tab first.',
    description:
      'Error of the Queue Settings dialog when Save is pressed while a question would be refused. Questionnaire is the name of a tab.',
  },
  questionnaireRefused: {
    id: 'reviewQueues.queueSettings.questionnaireRefused',
    defaultMessage: 'The questionnaire was not saved: {reason}',
    description:
      'Error of the Queue Settings dialog when the server refused the questionnaire. {reason} is the reason the server gave, in English, shown as it is.',
  },
});

/** A refused call: its action phrase and what it threw, worded at render. */
type ApiFailure = { readonly action: TypedMessageDescriptor<NoMessageValues>; readonly cause: unknown };

/** Why Reload queue failed: a message worded at render, or a refused call. */
type ReloadError = { readonly message: TypedMessageDescriptor<NoMessageValues> } | ApiFailure;

interface QueueDefinitionModalProps {
  visible: boolean;
  /** The queue being edited; null to create one. */
  queue: ReviewQueueDefinition | null;
  /** A Test Studio queue's settings to edit instead of a production queue. */
  testSet?: TestSetQueueTarget | null;
  /** Ids already in use, refused when creating. */
  existingIds: readonly string[];
  annotators: readonly string[];
  annotatorsLoading: boolean;
  onDismiss: () => void;
  /** The saved production queue, or the saved settings of a Test Studio queue. */
  onSaved: (queue?: ReviewQueueDefinition, testSetSettings?: TestSetQueueTarget) => void;
}

const QueueDefinitionModal = ({
  visible,
  queue,
  testSet = null,
  existingIds,
  annotators,
  annotatorsLoading,
  onDismiss,
  onSaved,
}: QueueDefinitionModalProps): React.JSX.Element => {
  const intl = useIntl();
  const creating = !queue && !testSet;
  const [id, setId] = useState('');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [priority, setPriority] = useState('0');
  const [timeLimit, setTimeLimit] = useState(String(DEFAULT_TIME_LIMIT_MINUTES));
  const [enabled, setEnabled] = useState(true);
  const [eligible, setEligible] = useState<readonly MultiselectProps.Option[]>([]);
  // Not edited here; saved back unchanged.
  const [checklist, setChecklist] = useState<string[]>([]);
  // The reason lists. A new queue's reject and release lists left empty get the server's
  // defaults; its accepted and reroute lists start empty.
  const [rejectReasons, setRejectReasons] = useState<ReasonListItem[]>([]);
  const [releaseReasons, setReleaseReasons] = useState<ReasonListItem[]>([]);
  const [acceptedReasons, setAcceptedReasons] = useState<ReasonListItem[]>([]);
  const [reroutedReasons, setReroutedReasons] = useState<ReasonListItem[]>([]);
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<ApiFailure | null>(null);
  // The production queue the form was filled from: the prop, or a reload after a
  // refused save. Its version is what a save is checked against.
  const [base, setBase] = useState<ReviewQueueDefinition | null>(queue);
  // The last save was refused because someone else changed the queue.
  const [changed, setChanged] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [reloadError, setReloadError] = useState<ReloadError | null>(null);
  // The Questionnaire tab: the questions as edited, the signature of the questions the form
  // was filled with (a save sends the questionnaire only when it differs), and what the
  // queue's items show.
  const [questions, setQuestions] = useState<DraftQuestion[]>([]);
  const [filledSignature, setFilledSignature] = useState('');
  // The two content settings as the form was filled: each is sent only once changed.
  const [filled, setFilled] = useState<{ extractedData: ExtractedDataMode; documentPages: DocumentPagesMode }>({
    extractedData: 'edit',
    documentPages: 'shown',
  });
  const [extractedData, setExtractedData] = useState<ExtractedDataMode>('edit');
  const [documentPages, setDocumentPages] = useState<DocumentPagesMode>('shown');
  const [questionOpen, setQuestionOpen] = useState(false);
  const [tab, setTab] = useState('general');
  const [formError, setFormError] = useState<string | null>(null);

  const fill = (from: ReviewQueueDefinition | null) => {
    setBase(from);
    setId(testSet?.testSetId ?? from?.id ?? '');
    setName(testSet?.name ?? from?.name ?? '');
    setDescription(testSet?.description ?? from?.description ?? '');
    setPriority(String(testSet?.priority ?? from?.priority ?? 0));
    setTimeLimit(String(testSet?.claimLeaseMinutes ?? from?.timeLimitMinutes ?? DEFAULT_TIME_LIMIT_MINUTES));
    setEnabled(from?.enabled ?? true);
    setEligible((testSet?.eligibleAnnotators ?? from?.eligibleAnnotators ?? []).map((e) => ({ value: e, label: e })));
    setChecklist([...(testSet?.checklist ?? from?.checklist ?? [])]);
    setReleaseReasons(plainReasonItems(testSet?.releaseReasons ?? from?.releaseReasons));
    setRejectReasons(plainReasonItems(testSet ? [] : from?.rejectReasons));
    setAcceptedReasons(keyedReasonItems(testSet ? [] : from?.acceptedReasons));
    setReroutedReasons(keyedReasonItems(testSet ? [] : from?.reroutedReasons));
    const drafts = draftFromQuestionnaire(parseQuestionnaire(from?.questionnaire), from?.checklist ?? []);
    setQuestions(drafts);
    setFilledSignature(draftSignature(drafts));
    const content = { extractedData: extractedDataMode(from?.extractedData), documentPages: documentPagesMode(from?.documentPages) };
    setFilled(content);
    setExtractedData(content.extractedData);
    setDocumentPages(content.documentPages);
    setQuestionOpen(false);
    setTab('general');
    setFormError(null);
    setSubmitted(false);
    setError(null);
    setChanged(false);
    setReloadError(null);
  };

  // Refilled when the dialog opens or is pointed at another queue, not when the parent
  // hands it a fresh copy of the same one (a page's poll does): that would discard what
  // has been typed, and a newer copy is what a refused save and Reload are for.
  const target = testSet ? `testset:${testSet.testSetId}` : queue ? `queue:${queue.id}` : 'new';
  useEffect(() => {
    if (!visible) return;
    fill(queue);
  }, [visible, target]);

  /** Refill the form from the queue as it is stored now, after a refused save. */
  const reload = async () => {
    if (!base) return;
    setReloading(true);
    setReloadError(null);
    try {
      const current = (await listReviewQueues()).find((q) => q.id === base.id);
      if (current) fill(current);
      else setReloadError({ message: messages.goneQueue });
    } catch (err) {
      setReloadError({ action: messages.reloadQueueAction, cause: err });
    } finally {
      setReloading(false);
    }
  };

  const idError = !creating
    ? undefined
    : !QUEUE_ID_PATTERN.test(id)
      ? intl.formatMessage(messages.idRule)
      : existingIds.includes(id)
        ? intl.formatMessage(messages.idTaken)
        : undefined;
  const nameError = name.trim() ? undefined : intl.formatMessage(messages.nameRequired);
  const priorityNumber = Number(priority);
  const priorityError =
    priority.trim() !== '' && Number.isInteger(priorityNumber) && priorityNumber >= MIN_PRIORITY && priorityNumber <= MAX_PRIORITY
      ? undefined
      : intl.formatMessage(messages.priorityWhole);
  const timeLimitNumber = Number(timeLimit);
  const timeLimitError =
    Number.isInteger(timeLimitNumber) && timeLimitNumber >= 1 && timeLimitNumber <= MAX_TIME_LIMIT_MINUTES
      ? undefined
      : intl.formatMessage(messages.timeLimitRange, { max: MAX_TIME_LIMIT_MINUTES });
  // An existing queue keeps at least one reject and one release reason; a new one may
  // leave them empty for the defaults.
  const plainRequired = !creating;
  const reasonsError =
    reasonListErrors('plain', releaseReasons, { required: plainRequired }, intl) ??
    (testSet
      ? undefined
      : (reasonListErrors('plain', rejectReasons, { required: plainRequired }, intl) ??
        reasonListErrors('keyed', acceptedReasons, {}, intl) ??
        reasonListErrors('keyed-target', reroutedReasons, {}, intl)));
  const texts = (items: readonly ReasonListItem[]) => items.map((r) => r.label.trim());
  const entries = (items: readonly ReasonListItem[], withTarget: boolean) =>
    items.map((r) => ({ key: r.key, label: r.label.trim(), ...(withTarget ? { target: (r.target ?? '').trim() } : {}) }));

  const annotatorOptions: MultiselectProps.Option[] = [
    ...annotators.map((e) => ({ value: e, label: e })),
    // Keep a saved email that is no longer an Annotator visible, so it can be removed.
    ...eligible.filter((o) => !annotators.includes(o.value ?? '')),
  ];

  const savedQuestionnaire = parseQuestionnaire(base?.questionnaire);

  const save = async () => {
    setSubmitted(true);
    setFormError(null);
    if (idError || nameError || priorityError || timeLimitError || reasonsError) {
      setTab('general');
      return;
    }
    if (!testSet && (questionOpen || Object.keys(draftProblems(questions)).length > 0)) {
      setTab('questionnaire');
      setFormError(intl.formatMessage(questionOpen ? messages.finishQuestion : messages.fixQuestions));
      return;
    }
    setSaving(true);
    setError(null);
    if (testSet) {
      const eligibleAnnotators = eligible.map((o) => o.value as string);
      try {
        await updateTestSetQueue({
          testSetId: testSet.testSetId,
          description: description.trim(),
          priority: priorityNumber,
          timeLimitMinutes: timeLimitNumber,
          eligibleAnnotators,
          checklist,
          releaseReasons: texts(releaseReasons),
        });
        onSaved(undefined, {
          ...testSet,
          description: description.trim(),
          priority: priorityNumber,
          claimLeaseMinutes: timeLimitNumber,
          eligibleAnnotators,
          releaseReasons: texts(releaseReasons),
        });
      } catch (err) {
        setError({ action: messages.saveSettingsAction, cause: err });
      } finally {
        setSaving(false);
      }
      return;
    }
    const input: ReviewQueueDefinitionInput = {
      id: base?.id ?? id,
      name: name.trim(),
      description: description.trim(),
      priority: priorityNumber,
      timeLimitMinutes: timeLimitNumber,
      eligibleAnnotators: eligible.map((o) => o.value as string),
      // Replaced by the questionnaire once one is saved; until then sent back as it is.
      checklist: savedQuestionnaire ? [] : checklist,
      // The questionnaire settings are sent only when changed (an update keeps what is stored
      // when they are left out), so opening the dialog never turns a checklist into
      // questions, and an API from before questionnaires, which refuses arguments it does
      // not know, still saves a queue whose questionnaire settings nobody touched.
      ...(draftSignature(questions) !== filledSignature ? { questionnaire: JSON.stringify(toQuestionnaireInput(questions)) } : {}),
      ...(extractedData !== filled.extractedData ? { extractedData } : {}),
      ...(documentPages !== filled.documentPages ? { documentPages } : {}),
      // A new queue's empty reject or release list is left out, so the defaults apply.
      rejectReasons: rejectReasons.length > 0 ? texts(rejectReasons) : undefined,
      releaseReasons: releaseReasons.length > 0 ? texts(releaseReasons) : undefined,
      acceptedReasons: entries(acceptedReasons, false),
      reroutedReasons: entries(reroutedReasons, true),
      enabled,
      // The version this form was filled from, so a save over someone else's change is
      // refused. Left out when the API did not report one.
      version: creating ? undefined : (base?.version ?? undefined),
    };
    try {
      onSaved(creating ? await createReviewQueue(input) : await updateReviewQueue(input));
    } catch (err) {
      if (!creating && isQueueChangedError(err)) setChanged(true);
      else if (reviewErrorCode(err) === 'BAD_QUESTIONNAIRE') {
        setTab('questionnaire');
        const reason = extractGraphQLErrorMessage(err).replace(/^.*?BAD_QUESTIONNAIRE:\s*/, '');
        setFormError(intl.formatMessage(messages.questionnaireRefused, { reason }));
      } else setError({ action: creating ? messages.createQueueAction : messages.saveQueueAction, cause: err });
    } finally {
      setSaving(false);
    }
  };

  /** The info popover beside a reason list's label. */
  const reasonInfo = (content: TypedMessageDescriptor<NoMessageValues>, label: TypedMessageDescriptor<NoMessageValues>) => (
    <InfoPopover content={intl.formatMessage(content)} ariaLabel={intl.formatMessage(label)} />
  );

  // The fields every queue has: the whole dialog for a Test Studio queue, the General tab otherwise.
  const general = (
    <SpaceBetween size="m">
      {/* Each pair in the two columns has a one-line description on both fields, so the
          inputs stay level; longer detail goes under the input as constraint text. */}
      <ColumnLayout columns={2}>
        {!testSet && (
          <FormField
            label={intl.formatMessage(messages.idLabel)}
            description={intl.formatMessage(messages.idDescription)}
            constraintText={intl.formatMessage(messages.idConstraint)}
            errorText={submitted ? idError : undefined}
          >
            <Input
              value={id}
              disabled={!creating}
              placeholder={intl.formatMessage(messages.example, { example: 'claims-high-value' })}
              onChange={({ detail }) => setId(detail.value)}
            />
          </FormField>
        )}
        {!testSet && (
          <FormField
            label={intl.formatMessage(messages.nameLabel)}
            description={intl.formatMessage(messages.nameDescription)}
            errorText={submitted ? nameError : undefined}
          >
            <Input
              value={name}
              placeholder={intl.formatMessage(messages.example, { example: intl.formatMessage(messages.nameExample) })}
              onChange={({ detail }) => setName(detail.value)}
            />
          </FormField>
        )}
        <FormField
          label={intl.formatMessage(messages.priorityLabel)}
          description={intl.formatMessage(messages.priorityDescription)}
          constraintText={intl.formatMessage(messages.priorityConstraint)}
          errorText={submitted ? priorityError : undefined}
        >
          <Input
            type="number"
            inputMode="numeric"
            value={priority}
            nativeInputAttributes={{ min: MIN_PRIORITY, max: MAX_PRIORITY, step: 1 }}
            onChange={({ detail }) => setPriority(detail.value)}
          />
        </FormField>
        <FormField
          label={intl.formatMessage(messages.timeLimitLabel)}
          description={intl.formatMessage(messages.timeLimitDescription)}
          constraintText={intl.formatMessage(messages.timeLimitConstraint, { max: MAX_TIME_LIMIT_MINUTES })}
          errorText={submitted ? timeLimitError : undefined}
        >
          <Input
            type="number"
            inputMode="numeric"
            value={timeLimit}
            nativeInputAttributes={{ min: 1, max: MAX_TIME_LIMIT_MINUTES, step: 1 }}
            onChange={({ detail }) => setTimeLimit(detail.value)}
          />
        </FormField>
        {!testSet && (
          <FormField
            label={intl.formatMessage(messages.enabledLabel)}
            description={intl.formatMessage(messages.enabledDescription)}
            constraintText={intl.formatMessage(base?.isDefaultQueue ? messages.enabledDefaultConstraint : messages.enabledConstraint)}
          >
            {/* Named by the field's label alone: the text beside the switch says its
                state, and as part of the name it repeated the label ("Enabled Enabled"). */}
            <Toggle
              checked={enabled}
              ariaLabel={intl.formatMessage(messages.enabledLabel)}
              onChange={({ detail }) => setEnabled(detail.checked)}
            >
              <FormattedMessage {...(enabled ? messages.enabledOn : messages.enabledOff)} />
            </Toggle>
          </FormField>
        )}
      </ColumnLayout>
      <FormField label={intl.formatMessage(messages.descriptionLabel)} stretch>
        <Textarea value={description} rows={2} onChange={({ detail }) => setDescription(detail.value)} />
      </FormField>
      {!testSet && (
        <FormField
          label={intl.formatMessage(messages.acceptedReasonsLabel)}
          info={reasonInfo(messages.acceptedReasonsInfo, messages.acceptedReasonsInfoLabel)}
          description={intl.formatMessage(messages.acceptedReasonsDescription)}
          stretch
        >
          <ReasonListEditor kind="keyed" items={acceptedReasons} onChange={setAcceptedReasons} showErrors={submitted} />
        </FormField>
      )}
      {!testSet && (
        <FormField
          label={intl.formatMessage(messages.reroutedReasonsLabel)}
          info={reasonInfo(messages.reroutedReasonsInfo, messages.reroutedReasonsInfoLabel)}
          description={intl.formatMessage(messages.reroutedReasonsDescription)}
          stretch
        >
          <ReasonListEditor
            kind="keyed-target"
            items={reroutedReasons}
            onChange={setReroutedReasons}
            queueOptions={existingIds.filter((q) => q !== (base?.id ?? id)).map((q) => ({ id: q, name: q }))}
            showErrors={submitted}
          />
        </FormField>
      )}
      {!testSet && (
        <FormField
          label={intl.formatMessage(messages.rejectReasonsLabel)}
          info={reasonInfo(messages.rejectReasonsInfo, messages.rejectReasonsInfoLabel)}
          description={intl.formatMessage(messages.rejectReasonsDescription)}
          constraintText={creating ? intl.formatMessage(messages.defaultReasonsConstraint) : undefined}
          stretch
        >
          <ReasonListEditor
            kind="plain"
            items={rejectReasons}
            onChange={setRejectReasons}
            required={plainRequired}
            showErrors={submitted}
            emptyText={creating ? intl.formatMessage(messages.defaultReasonsApply) : undefined}
          />
        </FormField>
      )}
      <FormField
        label={intl.formatMessage(messages.releaseReasonsLabel)}
        info={reasonInfo(messages.releaseReasonsInfo, messages.releaseReasonsInfoLabel)}
        description={intl.formatMessage(messages.releaseReasonsDescription)}
        constraintText={creating ? intl.formatMessage(messages.defaultReasonsConstraint) : undefined}
        stretch
      >
        <ReasonListEditor
          kind="plain"
          items={releaseReasons}
          onChange={setReleaseReasons}
          required={plainRequired}
          showErrors={submitted}
          emptyText={creating ? intl.formatMessage(messages.defaultReasonsApply) : undefined}
        />
      </FormField>
      <FormField
        label={intl.formatMessage(messages.annotatorsLabel)}
        description={intl.formatMessage(testSet ? messages.annotatorsTestSetDescription : messages.annotatorsProductionDescription)}
        stretch
      >
        <Multiselect
          selectedOptions={eligible}
          onChange={({ detail }) => setEligible(detail.selectedOptions)}
          options={annotatorOptions}
          filteringType="auto"
          statusType={annotatorsLoading ? 'loading' : 'finished'}
          loadingText={intl.formatMessage(messages.annotatorsLoading)}
          placeholder={intl.formatMessage(eligible.length > 0 ? messages.annotatorsAddPlaceholder : messages.annotatorsPlaceholder)}
          deselectAriaLabel={(option) => intl.formatMessage(messages.annotatorRemove, { email: option.label ?? option.value ?? '' })}
          empty={intl.formatMessage(messages.annotatorsEmpty)}
        />
      </FormField>
    </SpaceBetween>
  );

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      size="large"
      header={
        creating
          ? intl.formatMessage(messages.createTitle)
          : intl.formatMessage(messages.settingsTitle, { name: testSet?.name ?? base?.name ?? '' })
      }
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button variant="primary" loading={saving} onClick={() => void save()}>
              <FormattedMessage {...(creating ? messages.create : messages.save)} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <Form errorText={formError ?? (error ? describeApiError(error.cause, error.action, intl) : undefined)}>
        <SpaceBetween size="m">
          {changed && (
            <Alert
              type="warning"
              header={intl.formatMessage(messages.changedTitle)}
              action={
                <Button loading={reloading} onClick={() => void reload()}>
                  <FormattedMessage {...messages.reload} />
                </Button>
              }
            >
              <FormattedMessage {...messages.changedBody} />
              {reloadError && (
                <Box color="text-status-error">
                  {'action' in reloadError ? (
                    describeApiError(reloadError.cause, reloadError.action, intl)
                  ) : (
                    <FormattedMessage {...reloadError.message} />
                  )}
                </Box>
              )}
            </Alert>
          )}
          {base?.isDefaultQueue && (
            <Alert type="info">
              <FormattedMessage {...messages.defaultQueueNote} />
            </Alert>
          )}
          {testSet && (
            <Alert type="info">
              <FormattedMessage {...messages.testSetNote} values={{ name: testSet.name }} />
            </Alert>
          )}
          {testSet ? (
            general
          ) : (
            <Tabs
              activeTabId={tab}
              onChange={({ detail }) => setTab(detail.activeTabId)}
              tabs={[
                { id: 'general', label: intl.formatMessage(messages.generalTab), content: general },
                {
                  id: 'questionnaire',
                  label: intl.formatMessage(messages.questionnaireTab),
                  content: (
                    <QuestionnaireEditor
                      questions={questions}
                      onQuestionsChange={setQuestions}
                      extractedData={extractedData}
                      onExtractedDataChange={setExtractedData}
                      documentPages={documentPages}
                      onDocumentPagesChange={setDocumentPages}
                      version={savedQuestionnaire?.version ?? null}
                      onEditingChange={setQuestionOpen}
                    />
                  ),
                },
              ]}
            />
          )}
        </SpaceBetween>
      </Form>
    </Modal>
  );
};

export default QueueDefinitionModal;
