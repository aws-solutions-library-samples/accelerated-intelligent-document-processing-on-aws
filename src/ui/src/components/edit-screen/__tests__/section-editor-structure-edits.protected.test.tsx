// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Add item, remove item and Add field are not offered while a tokenized section's real
 * values are shown (#1325): edits made then live outside the working copy until they
 * are turned back into tokens, and the structure edits act on the working copy.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../common/PageImageViewer', () => ({ default: () => null }));
vi.mock('../../document-viewer/JSONEditorTab', () => ({ default: () => null }));
vi.mock('../protected-values', () => ({
  useProtectedValues: ({ data }: { data: Record<string, unknown> | null }) => ({
    controls: null,
    notice: null,
    shown: true,
    data,
    setData: () => {},
    originalPages: null,
    blocksSectionChange: null,
    pendingEdits: false,
    applyFailed: false,
    applyPending: async () => data,
    reset: () => {},
  }),
}));

import SectionEditor from '../SectionEditor';

const SCHEMA = {
  $id: 'Invoice',
  type: 'object',
  properties: {
    InvoiceNumber: { type: 'string' },
    LineItems: { type: 'array', items: { type: 'object', properties: { Amount: { type: 'number' } } } },
  },
};
const LOADED = { document_class: { type: 'Invoice' }, inference_result: { LineItems: [{ Amount: 1 }] } };

describe('structure edits while real values are shown', () => {
  it('offers no Add item, remove or Add field', async () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <SectionEditor
          objectKey="set/input/doc.pdf"
          sections={[{ sectionId: '1', documentClass: 'Invoice', resultUri: 's3://b/r', pageIds: [] }]}
          pages={[]}
          isReadOnly={false}
          loadSection={async () => ({ data: JSON.parse(JSON.stringify(LOADED)), raw: JSON.stringify(LOADED) })}
          onSave={async () => undefined}
          mergedConfig={{ classes: [SCHEMA] }}
          structureEdits
        />
      </IntlProvider>,
    );
    await waitFor(() => expect(screen.queryAllByText(/^Document Data/).length).toBeGreaterThan(0));
    expect(screen.queryByRole('button', { name: 'Add an item to LineItems' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Remove item 1 of LineItems' })).toBeNull();
    expect(screen.queryByText('Add field')).toBeNull();
  });
});
