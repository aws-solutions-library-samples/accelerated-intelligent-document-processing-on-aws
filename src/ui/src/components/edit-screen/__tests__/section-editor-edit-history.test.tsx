// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Field edits are recorded by the server, never by the editor. What has to hold: a save
 * that changed a field sends the section as edited, with its `_editHistory` as loaded
 * (the server builds the entry and records the edit in the document's history); and a
 * save with no field change sends nothing.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, render, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../common/PageImageViewer', () => ({ default: () => null }));
vi.mock('../../document-viewer/FormFieldRenderer', () => ({ default: () => null }));
vi.mock('../../document-viewer/JSONEditorTab', () => ({ default: () => null }));

import SectionEditor from '../SectionEditor';
import type { SectionEditorContext, SectionEditorController } from '../SectionEditor';

const ORIGINAL = { inference_result: { Name: 'Ann', Total: 10 }, _editHistory: [{ timestamp: 't0', editedBy: 'x' }] };

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const setup = async () => {
  const onSave = vi.fn(async (_id: string, _data: Record<string, unknown>) => undefined);
  const controller: { current: SectionEditorController | null } = { current: null };
  let ctx: SectionEditorContext | null = null;
  render(
    <SectionEditor
      objectKey="in/doc.pdf"
      sections={[{ sectionId: '1', resultUri: 's3://b/r', pageIds: [] }]}
      pages={[]}
      isReadOnly={false}
      loadSection={async () => ({ data: JSON.parse(JSON.stringify(ORIGINAL)), raw: JSON.stringify(ORIGINAL) })}
      onSave={onSave}
      controllerRef={controller}
      headerExtras={(c) => {
        ctx = c;
        return null;
      }}
    />,
    { wrapper: English },
  );
  await waitFor(() => expect(ctx?.data).not.toBeNull());
  return { onSave, controller, ctx: () => ctx! };
};

describe('SectionEditor edit history', () => {
  it('sends the edited section with its edit history as loaded', async () => {
    const { onSave, controller, ctx } = await setup();
    act(() => ctx().setData({ ...ctx().data!, inference_result: { Name: 'Bob', Total: 10 } }));
    await act(async () => {
      await controller.current!.save();
    });
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0][1]).toEqual({ inference_result: { Name: 'Bob', Total: 10 }, _editHistory: ORIGINAL._editHistory });
  });

  it('saves nothing when no field changed', async () => {
    const { onSave, controller } = await setup();
    await act(async () => {
      await controller.current!.save();
    });
    expect(onSave).not.toHaveBeenCalled();
  });
});
