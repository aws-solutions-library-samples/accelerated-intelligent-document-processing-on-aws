// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The manifest entry for a document whose details could not be fetched stays today's English; the
 * download dialog words it from `shown`.
 */
import { describe, expect, it } from 'vitest';
import { hydrationErrorEntry } from '../DocumentList.export';

describe('hydrationErrorEntry', () => {
  it('names the document and says only its attributes were exported', () => {
    expect(hydrationErrorEntry('doc/a.pdf')).toEqual({
      path: '(document details)',
      document: 'doc/a.pdf',
      message: 'Could not fetch document details — only document attributes were exported for this document',
      shown: {
        path: expect.objectContaining({ id: 'documents.export.detailsPath' }),
        message: expect.objectContaining({ id: 'documents.export.detailsUnavailable' }),
      },
    });
  });
});
