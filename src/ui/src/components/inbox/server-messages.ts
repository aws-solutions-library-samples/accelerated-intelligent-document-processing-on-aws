// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Inbox messages the server writes, in the reader's language. A message the server
// posts with a message key (`messageKey`) and its arguments (`messageArgs`) is worded
// here from the catalog; its stored `title` and `body` are the same text in English
// (idp_common.review_queues.notify and testset_docs), shown for a message with no key
// (one stored before keys existed, or from a producer that sends none), a key this
// build does not know, or arguments that do not fit the key.
import { defineMessages, type IntlShape, type MessageDescriptor, type TypedMessageDescriptor } from 'react-intl';

import type { InboxMessage } from '../../graphql/generated/operation-types';

type Item = { readonly item: string };
type ItemQueue = { readonly item: string; readonly queue: string };
type ItemTestSet = { readonly item: string; readonly testSet: string };
type Counts = { readonly skipped: number; readonly processed: number; readonly trouble: number };
type Totals = { readonly skipped: number; readonly total: number };

const messages = defineMessages<{
  queueItemsWaitingTitle: { readonly queue: string };
  queueItemsWaitingBody: { readonly queue: string; readonly profile: string };
  itemReassignedBody: ItemQueue;
  claimReleasedTitle: Item;
  claimReleasedForceRelease: Item;
  claimReleasedMove: Item;
  claimReleasedReprocessed: Item;
  claimReleasedReassign: Item;
  claimReleasedTakeOver: Item;
  claimReleasedSkipped: Item;
  claimReleasedEnded: Item;
  claimExpiringTitle: Item;
  claimExpiringBody: Item;
  claimExpiredTitle: Item;
  claimExpiredBody: Item;
  stillToCompleteTitle: Item;
  taskReminderDocumentBody: ItemQueue;
  taskReminderCaseBody: ItemQueue;
  bulkJobFinishedTitle: Totals;
  bulkJobCancelledTitle: Totals;
  bulkJobFailedTitle: Counts;
  bulkJobCountsBody: Counts;
  bulkJobCountsErrorBody: Counts & { readonly error: string };
  testSetAssignedBody: ItemTestSet & { readonly assignedBy: string };
  testSetAssignedByAdminBody: ItemTestSet;
  testSetUnassignedTitle: Item;
  testSetUnassignedBody: ItemTestSet;
  testSetReminderBody: ItemTestSet;
  mcpCredentialExpiringTitle: { readonly name: string };
  mcpCredentialExpiringBody: { readonly name: string; readonly clientId: string; readonly expiresAt: string };
}>({
  mcpCredentialExpiringTitle: {
    id: 'inbox.serverMessage.mcpCredentialExpiring.title',
    defaultMessage: 'MCP credential {name} expires soon',
    description:
      "Title of an Inbox message telling the user an MCP service credential they created expires soon. {name} is the credential's name, as its creator typed it. MCP is a product name.",
  },
  mcpCredentialExpiringBody: {
    id: 'inbox.serverMessage.mcpCredentialExpiring.body',
    defaultMessage:
      'The MCP credential {name} ({clientId}) expires on {expiresAt}. Rotate it on the MCP Configuration page to keep its callers working.',
    description:
      "Body of an Inbox message telling the user an MCP service credential they created expires soon. {name} is the credential's name, {clientId} its client id and {expiresAt} its expiry as an ISO 8601 time, as stored. MCP Configuration is a page name; to rotate is to replace the credential's secret.",
  },
  queueItemsWaitingTitle: {
    id: 'inbox.serverMessage.queueItemsWaiting.title',
    defaultMessage: '{queue}: documents waiting',
    description:
      "Title of an Inbox message telling a queue's Annotators that documents wait for review. {queue} is the queue's id, as stored.",
  },
  queueItemsWaitingBody: {
    id: 'inbox.serverMessage.queueItemsWaiting.body',
    defaultMessage: 'Documents are waiting for review in **{queue}** ({profile}).',
    description:
      "Body (Markdown: ** marks bold) of an Inbox message telling a queue's Annotators that documents wait. {queue} is the queue's id and {profile} a configuration profile name, as stored.",
  },
  itemReassignedBody: {
    id: 'inbox.serverMessage.itemReassigned.body',
    defaultMessage: 'An Admin assigned **{item}** in queue **{queue}** to you.',
    description:
      "Body (Markdown: ** marks bold) of an Inbox message telling an Annotator an Admin assigned them a review item. {item} is the document's file name (or a case's title) and {queue} the queue's id. Admin and Annotator are user roles.",
  },
  claimReleasedTitle: {
    id: 'inbox.serverMessage.claimReleased.title',
    defaultMessage: '{item}: claim released',
    description:
      "Title of an Inbox message telling a reviewer an item they held is no longer theirs. {item} is the document's file name or a case's title.",
  },
  claimReleasedForceRelease: {
    id: 'inbox.serverMessage.claimReleased.forceRelease',
    defaultMessage: 'An Admin released your claim. Your draft is kept.',
    description: 'Body of an Inbox message: an Admin unassigned the review item the reader held. Their draft of it is kept.',
  },
  claimReleasedMove: {
    id: 'inbox.serverMessage.claimReleased.move',
    defaultMessage: 'An Admin moved the item to another queue. Your draft is kept.',
    description: 'Body of an Inbox message: an Admin moved the review item the reader held to another queue. Their draft of it is kept.',
  },
  claimReleasedReprocessed: {
    id: 'inbox.serverMessage.claimReleased.reprocessed',
    defaultMessage: 'The document was reprocessed, so its review was withdrawn. Your draft is kept.',
    description:
      'Body of an Inbox message: the document the reader held for review was processed again, which ended its review. Their draft of it is kept.',
  },
  claimReleasedReassign: {
    id: 'inbox.serverMessage.claimReleased.reassign',
    defaultMessage: 'An Admin assigned the item to another reviewer. Your draft is kept.',
    description: 'Body of an Inbox message: an Admin gave the review item the reader held to someone else. Their draft of it is kept.',
  },
  claimReleasedTakeOver: {
    id: 'inbox.serverMessage.claimReleased.takeOver',
    defaultMessage: 'An Admin took over the item to finish it. Your draft stays with it.',
    description:
      "Body of an Inbox message: an Admin took the review item the reader held, to finish it themselves, starting from the reader's draft.",
  },
  claimReleasedSkipped: {
    id: 'inbox.serverMessage.claimReleased.skipped',
    defaultMessage: 'The review was skipped; the document completes with its machine results.',
    description:
      "Body of an Inbox message: the review of an item the reader held was skipped, so the document completes with what processing extracted, not the reader's edits.",
  },
  claimReleasedEnded: {
    id: 'inbox.serverMessage.claimReleased.ended',
    defaultMessage: 'Your claim ended. Your draft is kept.',
    description:
      'Body of an Inbox message: the review item the reader held is no longer theirs, for a reason the message does not name. Their draft of it is kept.',
  },
  claimExpiringTitle: {
    id: 'inbox.serverMessage.claimExpiring.title',
    defaultMessage: '{item}: claim expiring',
    description:
      "Title of an Inbox message warning a reviewer that their hold on an item ends soon. {item} is the document's file name or a case's title.",
  },
  claimExpiringBody: {
    id: 'inbox.serverMessage.claimExpiring.body',
    defaultMessage: 'Your claim expires soon. Keep working on the item to renew it.',
    description: 'Body of an Inbox message warning a reviewer that their hold on an item ends soon unless they keep working on it.',
  },
  claimExpiredTitle: {
    id: 'inbox.serverMessage.claimExpired.title',
    defaultMessage: '{item}: claim expired',
    description:
      "Title of an Inbox message telling a reviewer their hold on an item ended. {item} is the document's file name or a case's title.",
  },
  claimExpiredBody: {
    id: 'inbox.serverMessage.claimExpired.body',
    defaultMessage: 'Your claim expired and the item is back in its queue. Your draft is kept.',
    description:
      "Body of an Inbox message: the reader's hold on a review item ended, so others can claim it again. Their draft of it is kept.",
  },
  stillToCompleteTitle: {
    id: 'inbox.serverMessage.stillToComplete.title',
    defaultMessage: '{item}: still to complete',
    description:
      "Title of an Inbox reminder that an item assigned to the reader is still open after the queue's time limit. {item} is the document's file name or a case's title.",
  },
  taskReminderDocumentBody: {
    id: 'inbox.serverMessage.taskReminder.document',
    defaultMessage: '**{item}** in queue **{queue}** was assigned to you and is still open. Annotate and complete it from Home › Tasks.',
    description:
      'Body (Markdown: ** marks bold) of an Inbox reminder about a document assigned to the reader. {item} is its file name and {queue} the queue\'s id. "Home › Tasks" is the page path where the reader works their items.',
  },
  taskReminderCaseBody: {
    id: 'inbox.serverMessage.taskReminder.case',
    defaultMessage: '**{item}** in queue **{queue}** was assigned to you and is still open. Answer it from Home › Tasks.',
    description:
      "Body (Markdown: ** marks bold) of an Inbox reminder about a case's question assigned to the reader. {item} is the case's title and {queue} the queue's id. \"Home › Tasks\" is the page path where the reader works their items.",
  },
  bulkJobFinishedTitle: {
    id: 'inbox.serverMessage.bulkJob.finished.title',
    defaultMessage: 'Bulk Skip All Reviews finished: {skipped} skipped of {total}',
    description:
      'Title of an Inbox message telling the reader their bulk Skip All Reviews job finished. {skipped} is how many documents it skipped and {total} how many it looked at. "Skip All Reviews" names an action in the web UI.',
  },
  bulkJobCancelledTitle: {
    id: 'inbox.serverMessage.bulkJob.cancelled.title',
    defaultMessage: 'Bulk Skip All Reviews cancelled: {skipped} skipped of {total}',
    description:
      'Title of an Inbox message telling the reader their bulk Skip All Reviews job was cancelled. {skipped} is how many documents it skipped before then and {total} how many it looked at.',
  },
  bulkJobFailedTitle: {
    id: 'inbox.serverMessage.bulkJob.failed.title',
    defaultMessage: 'Bulk Skip All Reviews failed',
    description: 'Title of an Inbox message telling the reader their bulk Skip All Reviews job stopped with an error.',
  },
  bulkJobCountsBody: {
    id: 'inbox.serverMessage.bulkJob.counts',
    defaultMessage:
      '{skipped} skipped, {processed} processed{trouble, plural, =0 {} one {, # needs attention} other {, # need attention}}.',
    description:
      'Body of an Inbox message about a bulk Skip All Reviews job that ended. {skipped} is how many documents it skipped, {processed} how many it went through, and {trouble} how many failed or were not attempted (nothing is said when there are none).',
  },
  bulkJobCountsErrorBody: {
    id: 'inbox.serverMessage.bulkJob.countsError',
    defaultMessage:
      '{skipped} skipped, {processed} processed{trouble, plural, =0 {} one {, # needs attention} other {, # need attention}}. Error: {error}',
    description:
      'Body of an Inbox message about a bulk Skip All Reviews job that stopped with an error. The counts are as in the message without an error; {error} is the error code the job recorded, such as role_revoked, shown as it is.',
  },
  testSetAssignedBody: {
    id: 'inbox.serverMessage.testSet.assigned',
    defaultMessage: '{assignedBy} assigned **{item}** in test set **{testSet}** to you. Annotate it from Home › Tasks.',
    description:
      'Body (Markdown: ** marks bold) of an Inbox message telling an Annotator they were assigned a Test Studio document. {assignedBy} is the e-mail address of who assigned it, {item} the file name and {testSet} the test set\'s id. "Home › Tasks" is a page path.',
  },
  testSetAssignedByAdminBody: {
    id: 'inbox.serverMessage.testSet.assignedByAdmin',
    defaultMessage: 'An Admin assigned **{item}** in test set **{testSet}** to you. Annotate it from Home › Tasks.',
    description:
      'Body (Markdown: ** marks bold) of an Inbox message telling an Annotator an Admin assigned them a Test Studio document. {item} is the file name and {testSet} the test set\'s id. "Home › Tasks" is a page path.',
  },
  testSetUnassignedTitle: {
    id: 'inbox.serverMessage.testSet.unassigned.title',
    defaultMessage: '{item}: unassigned',
    description:
      'Title of an Inbox message telling an Annotator a Test Studio document is no longer assigned to them. {item} is the file name.',
  },
  testSetUnassignedBody: {
    id: 'inbox.serverMessage.testSet.unassigned.body',
    defaultMessage: '**{item}** in test set **{testSet}** is no longer assigned to you.',
    description:
      "Body (Markdown: ** marks bold) of an Inbox message telling an Annotator a Test Studio document is no longer assigned to them. {item} is the file name and {testSet} the test set's id.",
  },
  testSetReminderBody: {
    id: 'inbox.serverMessage.testSet.reminder',
    defaultMessage:
      '**{item}** in test set **{testSet}** was assigned to you and is still open. Annotate and complete it from Home › Tasks.',
    description:
      'Body (Markdown: ** marks bold) of an Inbox reminder about a Test Studio document assigned to the reader. {item} is the file name and {testSet} the test set\'s id. "Home › Tasks" is a page path.',
  },
});

type Descriptor = MessageDescriptor;

/**
 * One message key's wording: the catalog entries of its title and body (no title entry
 * when the title is the item's name alone, which reads the same in every language) and the
 * arguments both need, each a string or a number.
 */
interface ServerMessage {
  readonly title?: Descriptor;
  readonly body: Descriptor;
  readonly strings: readonly string[];
  readonly numbers?: readonly string[];
}

const d = (descriptor: MessageDescriptor): Descriptor => descriptor;
const COUNTS = ['skipped', 'total', 'processed', 'trouble'] as const;

const claimReleased = (body: TypedMessageDescriptor<Item>): ServerMessage => ({
  title: d(messages.claimReleasedTitle),
  body: d(body),
  strings: ['item'],
});

/** Every message key the server writes (the second argument of each notice's `_post`). */
export const SERVER_MESSAGES: Readonly<Record<string, ServerMessage>> = {
  'review.queueItemsWaiting': {
    title: d(messages.queueItemsWaitingTitle),
    body: d(messages.queueItemsWaitingBody),
    strings: ['queue', 'profile'],
  },
  'review.itemReassigned': { body: d(messages.itemReassignedBody), strings: ['item', 'queue'] },
  'review.claimReleased.forceRelease': claimReleased(messages.claimReleasedForceRelease),
  'review.claimReleased.move': claimReleased(messages.claimReleasedMove),
  'review.claimReleased.reprocessed': claimReleased(messages.claimReleasedReprocessed),
  'review.claimReleased.reassign': claimReleased(messages.claimReleasedReassign),
  'review.claimReleased.takeOver': claimReleased(messages.claimReleasedTakeOver),
  'review.claimReleased.skipped': claimReleased(messages.claimReleasedSkipped),
  'review.claimReleased.ended': claimReleased(messages.claimReleasedEnded),
  'review.claimExpiring': { title: d(messages.claimExpiringTitle), body: d(messages.claimExpiringBody), strings: ['item'] },
  'review.claimExpired': { title: d(messages.claimExpiredTitle), body: d(messages.claimExpiredBody), strings: ['item'] },
  'review.taskReminder.document': {
    title: d(messages.stillToCompleteTitle),
    body: d(messages.taskReminderDocumentBody),
    strings: ['item', 'queue'],
  },
  'review.taskReminder.case': {
    title: d(messages.stillToCompleteTitle),
    body: d(messages.taskReminderCaseBody),
    strings: ['item', 'queue'],
  },
  'review.bulkJob.finished': { title: d(messages.bulkJobFinishedTitle), body: d(messages.bulkJobCountsBody), strings: [], numbers: COUNTS },
  'review.bulkJob.cancelled': {
    title: d(messages.bulkJobCancelledTitle),
    body: d(messages.bulkJobCountsBody),
    strings: [],
    numbers: COUNTS,
  },
  'review.bulkJob.failed': { title: d(messages.bulkJobFailedTitle), body: d(messages.bulkJobCountsBody), strings: [], numbers: COUNTS },
  'review.bulkJob.failedWithError': {
    title: d(messages.bulkJobFailedTitle),
    body: d(messages.bulkJobCountsErrorBody),
    strings: ['error'],
    numbers: COUNTS,
  },
  'review.testSet.assigned': { body: d(messages.testSetAssignedBody), strings: ['item', 'testSet', 'assignedBy'] },
  'review.testSet.assignedByAdmin': { body: d(messages.testSetAssignedByAdminBody), strings: ['item', 'testSet'] },
  'review.testSet.unassigned': {
    title: d(messages.testSetUnassignedTitle),
    body: d(messages.testSetUnassignedBody),
    strings: ['item', 'testSet'],
  },
  'mcp.credentialExpiring': {
    title: d(messages.mcpCredentialExpiringTitle),
    body: d(messages.mcpCredentialExpiringBody),
    strings: ['name', 'clientId', 'expiresAt'],
  },
  'review.testSet.reminder': {
    title: d(messages.stillToCompleteTitle),
    body: d(messages.testSetReminderBody),
    strings: ['item', 'testSet'],
  },
};

/** The message's arguments when they are an object of the names and kinds its key needs. */
const argumentsFor = (entry: ServerMessage, raw: unknown): Record<string, string | number> | null => {
  let args: unknown = raw;
  if (typeof raw === 'string') {
    try {
      args = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (args == null || typeof args !== 'object' || Array.isArray(args)) return null;
  const values = args as Record<string, unknown>;
  const out: Record<string, string | number> = {};
  for (const name of entry.strings) {
    if (typeof values[name] !== 'string') return null;
    out[name] = values[name] as string;
  }
  for (const name of entry.numbers ?? []) {
    if (typeof values[name] !== 'number') return null;
    out[name] = values[name] as number;
  }
  return out;
};

/**
 * The message with its title and body in the reader's language, when the server gave it a
 * key this build words and arguments that fit it; otherwise the message as stored.
 */
export const localizeInboxMessage = <
  M extends Pick<InboxMessage, 'title' | 'body'> & { messageKey?: string | null; messageArgs?: unknown },
>(
  message: M,
  intl: IntlShape,
): M => {
  // Own keys only: a key such as `toString` names an inherited member, not an entry.
  const key = message.messageKey;
  const entry = key && Object.hasOwn(SERVER_MESSAGES, key) ? SERVER_MESSAGES[key] : undefined;
  if (!entry) return message;
  const args = argumentsFor(entry, message.messageArgs);
  if (args == null) return message;
  return {
    ...message,
    title: entry.title ? intl.formatMessage(entry.title, args) : message.title,
    body: intl.formatMessage(entry.body, args),
  };
};
