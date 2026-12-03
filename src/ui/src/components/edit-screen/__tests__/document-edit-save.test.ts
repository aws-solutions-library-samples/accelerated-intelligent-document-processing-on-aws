// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Saving a direct edit. What has to hold: a reviewer-only caller saves the prediction
 * through saveSectionReviewEdits and never writes the baseline; an Admin or Author saves
 * through saveDocumentSectionEdits, sending the section as edited, the sha256 of the text
 * it was made from, and the baseline only when it changed, and keeps the server's saved
 * text and its hash for the next save; nothing writes `_editHistory` or uploads a file; a
 * server refusal because the section was saved since (`STALE_EDIT`), or because the
 * document went into a review queue (`QUEUE_MANAGED`), says so; and changed paths drop
 * array indices.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));

import { IN_REVIEW_SAVE_REFUSED, STALE_SAVE_REFUSED, diffLeafPaths, saveDirectSectionEdits, sha256Hex } from '../document-edit-save';
import type { SaveDirectSectionEditsOptions } from '../document-edit-save';

const opts = (over: Partial<SaveDirectSectionEditsOptions> = {}): SaveDirectSectionEditsOptions => ({
  objectKey: 'in/doc.pdf',
  sectionId: '1',
  reviewerOnly: false,
  originalPrediction: { inference_result: { Name: 'A' }, _editHistory: [{ old: 1 }] },
  prediction: { inference_result: { Name: 'B' }, _editHistory: [{ old: 1 }] },
  baseHash: 'base-hash',
  originalBaseline: { inference_result: { Name: 'A' } },
  baseline: { inference_result: { Name: 'C' } },
  ...over,
});

const SAVED_TEXT = JSON.stringify({ inference_result: { Name: 'B' }, _editHistory: [{ old: 1 }, { historyId: 'h1' }] });
const SAVED_BASELINE = JSON.stringify({ inference_result: { Name: 'C' }, _editHistory: [{ historyId: 'h1' }] });

const queryName = (call: unknown[]) => String((call[0] as { query: string }).query);
const calls = (name: string) => graphql.mock.calls.filter((c) => queryName(c).includes(name)).map((c) => c[0].variables);
const fetchMock = vi.fn();

beforeEach(() => {
  graphql.mockReset().mockImplementation(async ({ query, variables }: { query: string; variables: Record<string, string> }) => {
    if (query.includes('saveDocumentSectionEdits')) {
      return {
        data: {
          saveDocumentSectionEdits: {
            sectionId: variables.sectionId,
            savedData: SAVED_TEXT,
            baseHash: 'next-hash',
            baselineData: variables.baselineData ? SAVED_BASELINE : null,
            baselineBaseHash: variables.baselineData ? 'next-baseline-hash' : null,
            historyRecorded: true,
          },
        },
      };
    }
    return { data: { saveSectionReviewEdits: { success: true } } };
  });
  fetchMock.mockReset();
  vi.stubGlobal('fetch', fetchMock);
});

// No direct save uploads a file or finishes a review.
afterEach(() => {
  expect(fetchMock).not.toHaveBeenCalled();
  expect(calls('uploadDocument')).toEqual([]);
  expect(calls('completeSectionReview')).toEqual([]);
});

describe('saveDirectSectionEdits', () => {
  it('saves a reviewer-only prediction through saveSectionReviewEdits, as edited, and skips the baseline', async () => {
    const saved = await saveDirectSectionEdits(opts({ reviewerOnly: true }));
    expect(graphql).toHaveBeenCalledTimes(1);
    const [sent] = calls('saveSectionReviewEdits');
    expect([sent.objectKey, sent.sectionId]).toEqual(['in/doc.pdf', '1']);
    expect(JSON.parse(sent.editedData)).toEqual({ inference_result: { Name: 'B' }, _editHistory: [{ old: 1 }] });
    expect(saved.baselineSkipped).toBe(true);
  });

  it('saves an Admin edit through saveDocumentSectionEdits with the base hash, and the changed baseline', async () => {
    const saved = await saveDirectSectionEdits(opts({ baselineBaseHash: 'old-baseline-hash' }));
    const [sent] = calls('saveDocumentSectionEdits');
    expect(sent).toMatchObject({ objectKey: 'in/doc.pdf', sectionId: '1', baseHash: 'base-hash', baselineBaseHash: 'old-baseline-hash' });
    // The section as edited: the server builds the edit history entry.
    expect(JSON.parse(sent.editedData)).toEqual({ inference_result: { Name: 'B' }, _editHistory: [{ old: 1 }] });
    expect(JSON.parse(sent.baselineData)).toEqual({ inference_result: { Name: 'C' } });
    expect(saved).toEqual({
      prediction: JSON.parse(SAVED_TEXT),
      baseline: JSON.parse(SAVED_BASELINE),
      baselineSkipped: false,
      baseHash: 'next-hash',
      baselineBaseHash: 'next-baseline-hash',
    });
  });

  it('sends no baseline when it did not change', async () => {
    const saved = await saveDirectSectionEdits(opts({ baseline: { inference_result: { Name: 'A' } } }));
    const [sent] = calls('saveDocumentSectionEdits');
    expect(sent).not.toHaveProperty('baselineData');
    expect(sent).not.toHaveProperty('baselineBaseHash');
    expect(saved.baseline).toEqual({ inference_result: { Name: 'A' } });
  });

  it('saves nothing when neither side changed', async () => {
    const saved = await saveDirectSectionEdits(
      opts({ prediction: opts().originalPrediction, baseline: { inference_result: { Name: 'A' } } }),
    );
    expect(graphql).not.toHaveBeenCalled();
    expect(saved.baseHash).toBe('base-hash');
  });

  it('asks for a reload when the section was saved since it was opened', async () => {
    graphql.mockRejectedValue({
      errors: [{ message: 'STALE_EDIT: the section was saved since you opened it; reload it', errorType: 'BadRequest' }],
    });
    await expect(saveDirectSectionEdits(opts())).rejects.toThrow(STALE_SAVE_REFUSED);
  });

  it('asks for a reload, and sends nothing, when the text it was made from is not known', async () => {
    await expect(saveDirectSectionEdits(opts({ baseHash: undefined }))).rejects.toThrow(STALE_SAVE_REFUSED);
    expect(graphql).not.toHaveBeenCalled();
  });

  it('says the document went into a review queue when the server refuses the save', async () => {
    graphql.mockRejectedValue({
      errors: [{ message: 'QUEUE_MANAGED: this document is in a review queue; work it from Review Queues', errorType: 'BadRequest' }],
    });
    await expect(saveDirectSectionEdits(opts())).rejects.toThrow(IN_REVIEW_SAVE_REFUSED);
    await expect(saveDirectSectionEdits(opts({ reviewerOnly: true }))).rejects.toThrow(IN_REVIEW_SAVE_REFUSED);
  });
});

describe('sha256Hex', () => {
  it('is the lowercase hex sha256 of the UTF-8 text', async () => {
    // printf 'abc' | shasum -a 256
    expect(await sha256Hex('abc')).toBe('ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
    // printf 'é' | shasum -a 256: the UTF-8 bytes, not UTF-16 code units.
    expect(await sha256Hex('é')).toBe('4a99557e4033c3539de2eb65472017cad5f9557f7a0625a09f1c3f6e2ba69c4c');
  });
});

describe('diffLeafPaths', () => {
  it('drops array indices from the changed paths', () => {
    const changes = diffLeafPaths(
      { inference_result: { Rows: [{ Amount: 1 }, { Amount: 2 }], Address: { City: 'X' } } },
      { inference_result: { Rows: [{ Amount: 1 }, { Amount: 3 }], Address: { City: 'Y' } } },
    );
    expect([...changes.keys()].sort()).toEqual(['Address.City', 'Rows.Amount']);
    expect(changes.get('Rows.Amount')).toEqual({ original: 2, current: 3 });
  });
});
