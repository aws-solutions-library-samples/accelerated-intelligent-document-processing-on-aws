// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Review Studio › Review Management: the system-wide queue definitions, the Annotators work is
// assigned to, and assigning Test Studio documents. Production items are assigned
// with reassignReviewItem and unassigned with forceReleaseReviewItem (review-api.ts).
// A queue is worked by the Annotators listed on it; Annotators claim its documents.
import { generateClient } from '../../api/client-shim';
import { raisedErrorMessages, UiError } from '../../hooks/utils/graphql-error';
import {
  assignTestSetDocuments as assignTestSetDocumentsMutation,
  claimTestSetDocument as claimTestSetDocumentMutation,
  createReviewQueue as createReviewQueueMutation,
  deleteReviewQueue as deleteReviewQueueMutation,
  getReviewQueueReferences as getReviewQueueReferencesQuery,
  listMyTestSetTasks as listMyTestSetTasksQuery,
  listAnnotators as listAnnotatorsQuery,
  listReviewQueues as listReviewQueuesQuery,
  listTestSetQueues as listTestSetQueuesQuery,
  unassignTestSetDocuments as unassignTestSetDocumentsMutation,
  updateTestSetQueue as updateTestSetQueueMutation,
  updateReviewQueue as updateReviewQueueMutation,
} from '../../graphql/generated';
import type {
  QueueReference,
  ReviewQueueDefinition,
  ReviewQueueDefinitionInput,
  TestSetDocumentAssignment,
  TestSetQueueSettings,
  TestSetQueueSettingsInput,
  TestSetQueueSummary,
  TestSetTask,
} from '../../graphql/generated/operation-types';

const client = generateClient();

/**
 * Emails of the Annotators: the members of the Cognito Annotator group, the only
 * people work can be assigned to (listAnnotators). A user is an Annotator when User
 * Management gives them the Annotator role or the external IdP maps them to it.
 */
export const listAnnotatorEmails = async (): Promise<string[]> => {
  const r = await client.graphql({ query: listAnnotatorsQuery });
  return (r.data?.listAnnotators ?? []).filter((e): e is string => !!e);
};

/** The most items one listAnnotators request asks about (the resolver's limit). */
const ASSIGN_ITEMS_PER_REQUEST = 100;

/**
 * Emails of the Annotators every one of `items` can be assigned to: listed on the item's
 * queue, with a configuration scope that includes the item's profile. The server decides,
 * as reassignReviewItem does, so the Assign dialog offers no one it would refuse. A
 * selection larger than one request is asked about in parts, keeping who is in every part.
 */
export const listEligibleAnnotatorEmails = async (items: readonly { objectKey: string; cycleId: string }[]): Promise<string[]> => {
  let eligible: string[] | null = null;
  for (let i = 0; i < items.length; i += ASSIGN_ITEMS_PER_REQUEST) {
    const part = items.slice(i, i + ASSIGN_ITEMS_PER_REQUEST).map(({ objectKey, cycleId }) => ({ objectKey, cycleId }));
    const r = await client.graphql({ query: listAnnotatorsQuery, variables: { items: part } });
    const emails = (r.data?.listAnnotators ?? []).filter((e): e is string => !!e);
    eligible = eligible == null ? emails : eligible.filter((e) => emails.includes(e));
    if (eligible.length === 0) break;
  }
  return eligible ?? [];
};

// ------------------------------------------------------------- queue definitions

/** Queue definitions per listReviewQueues request (the resolver's largest page). */
const QUEUES_PER_PAGE = 100;

/** Every production queue definition: listReviewQueues is paged, so this reads all of its pages. */
export const listReviewQueues = async (): Promise<ReviewQueueDefinition[]> => {
  const queues: ReviewQueueDefinition[] = [];
  let nextToken: string | null | undefined;
  do {
    const r = await client.graphql({ query: listReviewQueuesQuery, variables: { limit: QUEUES_PER_PAGE, nextToken } });
    const page = r.data?.listReviewQueues;
    queues.push(...(page?.items ?? []).filter((q): q is ReviewQueueDefinition => !!q));
    nextToken = page?.nextToken;
  } while (nextToken);
  return queues;
};

export const createReviewQueue = async (input: ReviewQueueDefinitionInput): Promise<ReviewQueueDefinition> => {
  const r = await client.graphql({ query: createReviewQueueMutation, variables: { input } });
  const q = r.data?.createReviewQueue;
  if (!q) throw new UiError(raisedErrorMessages.noResult, { operation: 'createReviewQueue' });
  return q;
};

export const updateReviewQueue = async (input: ReviewQueueDefinitionInput): Promise<ReviewQueueDefinition> => {
  const r = await client.graphql({ query: updateReviewQueueMutation, variables: { input } });
  const q = r.data?.updateReviewQueue;
  if (!q) throw new UiError(raisedErrorMessages.noResult, { operation: 'updateReviewQueue' });
  return q;
};

export const deleteReviewQueue = async (id: string): Promise<void> => {
  await client.graphql({ query: deleteReviewQueueMutation, variables: { id } });
};

/**
 * Every routing rule, in every configuration profile, that sends documents to a queue.
 * getReviewQueueReferences is paged by profile, so a page can hold no reference and still
 * be followed by another: this reads until there is no next page.
 */
export const getReviewQueueReferences = async (queueId: string): Promise<QueueReference[]> => {
  const references: QueueReference[] = [];
  let nextToken: string | null | undefined;
  do {
    const r = await client.graphql({ query: getReviewQueueReferencesQuery, variables: { queueId, nextToken } });
    const page = r.data?.getReviewQueueReferences;
    references.push(...(page?.items ?? []).filter((reference): reference is QueueReference => !!reference));
    nextToken = page?.nextToken;
  } while (nextToken);
  return references;
};

// ------------------------------------------------------------ Test Studio queues

export const assignTestSetDocuments = async (
  testSetId: string,
  objectKeys: string[],
  assigneeEmail: string,
): Promise<TestSetDocumentAssignment[]> => {
  const r = await client.graphql({ query: assignTestSetDocumentsMutation, variables: { testSetId, objectKeys, assigneeEmail } });
  return (r.data?.assignTestSetDocuments ?? []).filter((a): a is TestSetDocumentAssignment => !!a);
};

export const unassignTestSetDocuments = async (testSetId: string, objectKeys: string[]): Promise<TestSetDocumentAssignment[]> => {
  const r = await client.graphql({ query: unassignTestSetDocumentsMutation, variables: { testSetId, objectKeys } });
  return (r.data?.unassignTestSetDocuments ?? []).filter((a): a is TestSetDocumentAssignment => !!a);
};

/**
 * Claim one unassigned, unreviewed Test Studio document: it is assigned to the caller
 * (no expiry) and shows in Home › Tasks. Only an Annotator listed on the set's queue may.
 */
export const claimTestSetDocument = async (testSetId: string, objectKey: string): Promise<TestSetDocumentAssignment> => {
  const r = await client.graphql({ query: claimTestSetDocumentMutation, variables: { testSetId, objectKey } });
  const a = r.data?.claimTestSetDocument;
  if (!a) throw new UiError(raisedErrorMessages.noResult, { operation: 'claimTestSetDocument' });
  return a;
};

/**
 * The Test Studio queues, with their stored counts (one DynamoDB-only call). An Admin
 * gets every test set; an Annotator only the sets whose queue lists them.
 */
export const listTestSetQueues = async (): Promise<TestSetQueueSummary[]> => {
  const r = await client.graphql({ query: listTestSetQueuesQuery });
  return (r.data?.listTestSetQueues ?? []).filter((q): q is TestSetQueueSummary => !!q);
};

/** The caller's assigned Test Studio documents, across every set. */
export const listMyTestSetTasks = async (): Promise<TestSetTask[]> => {
  const r = await client.graphql({ query: listMyTestSetTasksQuery });
  return (r.data?.listMyTestSetTasks ?? []).filter((t): t is TestSetTask => !!t);
};

/** A test set's queue settings: description, priority, time limit, eligible Annotators, checklist. */
export const updateTestSetQueue = async (input: TestSetQueueSettingsInput): Promise<TestSetQueueSettings> => {
  const r = await client.graphql({ query: updateTestSetQueueMutation, variables: { input } });
  const q = r.data?.updateTestSetQueue;
  if (!q) throw new UiError(raisedErrorMessages.noResult, { operation: 'updateTestSetQueue' });
  return q;
};
