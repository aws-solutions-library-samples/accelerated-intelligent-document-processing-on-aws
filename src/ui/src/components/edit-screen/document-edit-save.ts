// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Saves a direct edit of one section (Save in the unified editor). An Admin or Author
// saves through saveDocumentSectionEdits: the server writes the prediction and, when it
// changed, the evaluation baseline at the same key, builds the section's `_editHistory`
// entry and records the edit in the document's history. The save names the text it was
// made from (`baseHash`, the sha256 of the section result as loaded or last saved), so a
// section saved by someone else since is refused (`STALE_EDIT`) rather than overwritten.
// A reviewer-only caller (no Admin or Author role) saves the prediction through
// saveSectionReviewEdits, which a Reviewer holding the document's review may call, and
// doesn't save the baseline. Nothing is reprocessed.
import { defineMessages, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { saveDocumentSectionEdits, saveSectionReviewEdits } from '../../graphql/generated';
import { raisedErrorMessages, UiError } from '../../hooks/utils/graphql-error';
import type { SaveDocumentSectionEditsMutation } from '../../graphql/generated/operation-types';
import { reviewErrorCode } from '../review-queues/review-api';
import { EditPageError } from './edit-messages';

const client = generateClient();

const messages = defineMessages<{ inReviewSaveRefused: NoMessageValues; staleSaveRefused: NoMessageValues }>({
  inReviewSaveRefused: {
    id: 'editScreen.directEdit.inReviewSaveRefused',
    defaultMessage: "This document is now in a review queue, so it can't be edited here. Reload the page to work on it in its queue.",
    description:
      'Why the section editor of a document\'s edit page could not save, shown after "Failed to save:": the server refused the save because the document went into a review queue after the page opened.',
  },
  staleSaveRefused: {
    id: 'editScreen.directEdit.staleSaveRefused',
    defaultMessage:
      'This section was saved by someone else after you opened it. Reload the page to see their changes, then make your edits again.',
    description:
      'Why the section editor of a document\'s edit page could not save, shown after "Failed to save:": the section\'s result changed on the server since the page loaded it, so saving would have overwritten those changes.',
  },
});

/** The refusals in English: their tests compare the thrown error's message with them. */
export const IN_REVIEW_SAVE_REFUSED = String(messages.inReviewSaveRefused.defaultMessage);
export const STALE_SAVE_REFUSED = String(messages.staleSaveRefused.defaultMessage);

/** The Web Crypto name of the hashing algorithm: technical, never shown. */
const SHA_ALGORITHM = 'SHA-256';

/** The lowercase hex sha256 of `text`'s UTF-8 bytes: the `baseHash` of a section result's text. */
export const sha256Hex = async (text: string): Promise<string> => {
  const digest = await crypto.subtle.digest(SHA_ALGORITHM, new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
};

export interface FieldChange {
  original: unknown;
  current: unknown;
}

export type FieldChanges = Map<string, FieldChange>;

/** The `inference_result` of a section result, or the object itself when it has none. */
const inferenceOf = (data: Record<string, unknown> | null | undefined): unknown =>
  data ? (data.inference_result ?? data.inferenceResult ?? data) : undefined;

/**
 * Leaf paths whose value differs between two section results, over their
 * `inference_result`. Array indices are dropped from the path ("LineItems.Rate"), the
 * convention the Edit history tab and the field renderer's baseline badges use.
 */
export const diffLeafPaths = (original: unknown, current: unknown): FieldChanges => {
  const changes: FieldChanges = new Map();
  const walk = (before: unknown, now: unknown, trail: string[]) => {
    if (typeof now !== 'object' || now === null) {
      if (JSON.stringify(before) !== JSON.stringify(now)) changes.set(trail.join('.') || 'root', { original: before, current: now });
      return;
    }
    if (Array.isArray(now)) {
      now.forEach((item, i) => walk(Array.isArray(before) ? before[i] : undefined, item, trail));
      return;
    }
    Object.entries(now as Record<string, unknown>).forEach(([k, v]) =>
      walk(before && typeof before === 'object' ? (before as Record<string, unknown>)[k] : undefined, v, [...trail, k]),
    );
  };
  walk(
    inferenceOf(original as Record<string, unknown> | null | undefined),
    inferenceOf(current as Record<string, unknown> | null | undefined),
    [],
  );
  return changes;
};

export interface SaveDirectSectionEditsOptions {
  objectKey: string;
  sectionId: string;
  /** A Reviewer without the Admin or Author role. */
  reviewerOnly: boolean;
  prediction: Record<string, unknown>;
  originalPrediction: Record<string, unknown>;
  /** The sha256 of the section result's text as loaded or last saved; required to save as an Admin or Author. */
  baseHash?: string;
  baseline: Record<string, unknown> | null;
  originalBaseline: Record<string, unknown> | null;
  /** The sha256 of the baseline's text as last saved here; null when it is not known. */
  baselineBaseHash?: string | null;
}

export interface SavedDirectSectionEdits {
  prediction: Record<string, unknown>;
  baseline: Record<string, unknown> | null;
  /** A reviewer-only caller's baseline edits, which were not saved (keep them as unsaved). */
  baselineSkipped: boolean;
  /** The saved text's sha256, for the next save; unchanged when nothing was written by saveDocumentSectionEdits. */
  baseHash?: string;
  baselineBaseHash?: string | null;
}

/** A server refusal in the user's words: the document went into a review queue, or the section was saved since. */
const refusal = (err: unknown): unknown => {
  const code = reviewErrorCode(err);
  if (code === 'QUEUE_MANAGED') return new EditPageError({ descriptor: messages.inReviewSaveRefused });
  if (code === 'STALE_EDIT') return new EditPageError({ descriptor: messages.staleSaveRefused });
  return err;
};

/** Save a direct edit of one section. Throws an Error with the server's message on failure. */
export const saveDirectSectionEdits = async ({
  objectKey,
  sectionId,
  reviewerOnly,
  prediction,
  originalPrediction,
  baseHash,
  baseline,
  originalBaseline,
  baselineBaseHash,
}: SaveDirectSectionEditsOptions): Promise<SavedDirectSectionEdits> => {
  const predictionChanged = diffLeafPaths(originalPrediction, prediction).size > 0;
  const baselineChanged = !!baseline && diffLeafPaths(originalBaseline, baseline).size > 0;

  if (reviewerOnly) {
    if (predictionChanged) {
      try {
        const response = await client.graphql({
          query: saveSectionReviewEdits,
          variables: { objectKey, sectionId, editedData: JSON.stringify(prediction) },
        });
        if (!response?.data?.saveSectionReviewEdits) throw new UiError(raisedErrorMessages.noData, { operation: 'saveSectionReviewEdits' });
      } catch (err) {
        throw refusal(err);
      }
    }
    return { prediction, baseline, baselineSkipped: baselineChanged, baseHash, baselineBaseHash };
  }

  if (!predictionChanged && !baselineChanged) return { prediction, baseline, baselineSkipped: false, baseHash, baselineBaseHash };
  // Without the text it was made from, the save could overwrite a newer one: reload first.
  if (!baseHash) throw new EditPageError({ descriptor: messages.staleSaveRefused });
  let saved: SaveDocumentSectionEditsMutation['saveDocumentSectionEdits'] | undefined;
  try {
    const response = await client.graphql({
      query: saveDocumentSectionEdits,
      variables: {
        objectKey,
        sectionId,
        editedData: JSON.stringify(prediction),
        baseHash,
        ...(baselineChanged ? { baselineData: JSON.stringify(baseline), baselineBaseHash: baselineBaseHash ?? null } : {}),
      },
    });
    saved = response?.data?.saveDocumentSectionEdits;
  } catch (err) {
    throw refusal(err);
  }
  if (!saved) throw new UiError(raisedErrorMessages.noData, { operation: 'saveDocumentSectionEdits' });
  return {
    prediction: JSON.parse(saved.savedData) as Record<string, unknown>,
    baseline: saved.baselineData ? (JSON.parse(saved.baselineData) as Record<string, unknown>) : baseline,
    baselineSkipped: false,
    baseHash: saved.baseHash,
    baselineBaseHash: saved.baselineBaseHash ?? baselineBaseHash,
  };
};
