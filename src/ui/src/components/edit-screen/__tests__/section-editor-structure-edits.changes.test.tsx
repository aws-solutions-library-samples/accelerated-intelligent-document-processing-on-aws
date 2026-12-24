// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The edited-field set the editor hands the field renderer (#1325): after a list item
 * is removed, the items below it moved up, and they are compared with their own loaded
 * values, so they are not reported as the annotator's edits.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, render, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const fieldProps = vi.fn();
vi.mock('../../common/PageImageViewer', () => ({ default: () => null }));
vi.mock('../../document-viewer/JSONEditorTab', () => ({ default: () => null }));
vi.mock('../../document-viewer/FormFieldRenderer', () => ({
  default: (props: Record<string, unknown>) => {
    fieldProps(props);
    return null;
  },
}));

import SectionEditor from '../SectionEditor';
import type { StructureEditing } from '../../common/structure-edits';

const SCHEMA = {
  $id: 'Invoice',
  type: 'object',
  properties: {
    LineItems: { type: 'array', items: { type: 'object', properties: { Description: { type: 'string' } } } },
  },
};
const LOADED = {
  document_class: { type: 'Invoice' },
  inference_result: { LineItems: [{ Description: 'A' }, { Description: 'B' }, { Description: 'C' }] },
};

const latest = () => fieldProps.mock.calls[fieldProps.mock.calls.length - 1][0] as Record<string, unknown>;

describe('edited fields after a removal', () => {
  it('reports no edit on the rows that moved up', async () => {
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
    await waitFor(() => expect(latest().structureEditing).toBeTruthy());
    act(() => (latest().structureEditing as StructureEditing).removeItem(['LineItems'], 0));
    await waitFor(() => expect((latest().value as { LineItems: unknown[] }).LineItems).toHaveLength(2));
    expect([...(latest().editedFieldPaths as Set<string>)]).toEqual([]);
  });
});
