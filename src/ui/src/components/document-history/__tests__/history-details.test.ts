// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import type { DocumentHistoryEntry } from '../history-api';

import { historyDetailLines } from '../history-details';

const intl = createIntl({ locale: 'en', messages: {} });

const entry = (event: string, details: unknown): DocumentHistoryEntry =>
  ({
    id: 'hist#1',
    at: '2026-12-02T10:00:00.000Z',
    event,
    actor: 'alice@example.com',
    source: 'doc',
    legacy: false,
    details: JSON.stringify(details),
  }) as DocumentHistoryEntry;

describe('historyDetailLines', () => {
  it('lists the sections and pages the server records, keyed section_id and page_id', () => {
    const lines = historyDetailLines(
      intl,
      entry('changes_processed', {
        sections: [{ section_id: '2', is_new: true }],
        pages: [{ page_id: 3, text_modified: true }],
      }),
    );
    expect(lines).toContain('Sections: 2');
    expect(lines).toContain('Pages: 3');
  });
});
