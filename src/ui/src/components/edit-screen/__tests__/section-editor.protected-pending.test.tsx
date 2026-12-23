// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Edits made while real values are shown are not left behind by the routes that do
 * not go through the Section menu: the autosave timer saves them (as tokens, through
 * applyPending), and a field focus request into another section saves them before
 * it switches, staying put when the save is refused.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const view = vi.hoisted(() => ({
  pendingEdits: true,
  applyFailed: false,
  applied: { inference_result: { Total: '[PII_NAME_0002]' } } as Record<string, unknown> | null,
  applyPending: vi.fn(),
}));
vi.mock('../protected-values', () => ({
  useProtectedValues: () => ({
    controls: null,
    notice: null,
    shown: false,
    data: null,
    setData: () => {},
    originalPages: null,
    blocksSectionChange: null,
    pendingEdits: view.pendingEdits,
    applyFailed: view.applyFailed,
    applyPending: view.applyPending,
    reset: () => {},
  }),
}));
vi.mock('../../common/PageImageViewer', () => ({ default: () => null }));
vi.mock('../../document-viewer/JSONEditorTab', () => ({ default: () => null }));
let fieldProps: Record<string, unknown> | null = null;
vi.mock('../../document-viewer/FormFieldRenderer', () => ({
  default: (props: Record<string, unknown>) => {
    fieldProps = props;
    return <div data-field-path="Total" />;
  },
}));

import SectionEditor from '../SectionEditor';
import type { FieldFocusRequest } from '../field-focus';
import type { ReviewSectionRef } from '../types';

const SECTIONS: ReviewSectionRef[] = [
  { sectionId: '1', documentClass: 'Invoice', resultUri: 's3://b/1', pageIds: [] },
  { sectionId: '2', documentClass: 'Invoice', resultUri: 's3://b/2', pageIds: [] },
];
const loadSection = vi.fn(async (sectionId: string) => {
  const data = { inference_result: { Total: `[PII_NAME_000${sectionId}]` } };
  return { data, raw: JSON.stringify(data) };
});
const onSave = vi.fn(async () => undefined);

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const editor = (props: { focusRequest?: FieldFocusRequest | null; autosaveMs?: number }) => (
  <SectionEditor
    objectKey="in/doc.pdf"
    sections={SECTIONS}
    pages={[]}
    isReadOnly={false}
    loadSection={loadSection}
    onSave={onSave}
    focusRequest={props.focusRequest ?? null}
    autosaveMs={props.autosaveMs}
  />
);

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  loadSection.mockClear();
  onSave.mockClear();
  view.pendingEdits = true;
  view.applyFailed = false;
  view.applied = { inference_result: { Total: '[PII_NAME_0002]' } };
  view.applyPending.mockReset();
  view.applyPending.mockImplementation(async () => view.applied);
});

describe('pending real-value edits', () => {
  it('are autosaved, as the tokens applyPending returns', async () => {
    render(editor({ autosaveMs: 50 }), { wrapper: English });
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    expect(view.applyPending).toHaveBeenCalled();
    expect(onSave).toHaveBeenCalledWith('1', view.applied);
  });

  it('are not retried by the timer after a failed conversion', async () => {
    view.applyFailed = true;
    render(editor({ autosaveMs: 20 }), { wrapper: English });
    await waitFor(() => expect(loadSection).toHaveBeenCalledWith('1'));
    await new Promise((r) => setTimeout(r, 120));
    expect(view.applyPending).not.toHaveBeenCalled();
    expect(onSave).not.toHaveBeenCalled();
  });

  it('are not retried through an ordinary edit after a failed conversion', async () => {
    view.applyFailed = true;
    render(editor({ autosaveMs: 20 }), { wrapper: English });
    await waitFor(() => expect(fieldProps).not.toBeNull());
    // An ordinary, untokenized edit makes the section dirty on its own account.
    act(() => (fieldProps!.onChange as (v: unknown) => void)({ Total: 'edited' }));
    await new Promise((r) => setTimeout(r, 120));
    expect(view.applyPending).not.toHaveBeenCalled();
    expect(onSave).not.toHaveBeenCalled();
  });

  it('are saved before a focus request opens another section', async () => {
    const { rerender } = render(editor({}), { wrapper: English });
    await waitFor(() => expect(loadSection).toHaveBeenCalledWith('1'));
    act(() => {
      rerender(editor({ focusRequest: { sectionId: '2', fieldPath: 'Total', nonce: 1 } }));
    });
    await waitFor(() => expect(loadSection).toHaveBeenCalledWith('2'));
    expect(onSave).toHaveBeenCalledWith('1', view.applied);
  });

  it('keep the section open when they cannot be turned into tokens', async () => {
    view.applied = null;
    const { rerender } = render(editor({}), { wrapper: English });
    await waitFor(() => expect(loadSection).toHaveBeenCalledWith('1'));
    act(() => {
      rerender(editor({ focusRequest: { sectionId: '2', fieldPath: 'Total', nonce: 1 } }));
    });
    await waitFor(() => expect(view.applyPending).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 50));
    expect(loadSection).not.toHaveBeenCalledWith('2');
    expect(onSave).not.toHaveBeenCalled();
  });
});
