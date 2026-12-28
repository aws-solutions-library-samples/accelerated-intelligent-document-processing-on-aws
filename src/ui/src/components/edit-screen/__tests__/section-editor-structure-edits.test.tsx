// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Add item, remove item and Add field in the ground-truth editor (#1325), through the
 * real field renderer. What has to hold: with `structureEdits` the Visual Editor offers
 * an Add item button under each list the class schema describes, a remove button on each
 * item and an Add field menu of the schema fields the extraction left out; each one
 * changes the working copy that Save sends; the bounds of `minItems` and `maxItems`
 * disable the buttons with the reason; nothing is offered without `structureEdits` (the
 * review and direct-edit modes) or read-only; and a save that breaks the schema's list
 * sizes or required fields is refused with the problems named, sending nothing.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../common/PageImageViewer', () => ({ default: () => null }));
const jsonProps = vi.fn();
vi.mock('../../document-viewer/JSONEditorTab', () => ({
  default: (props: Record<string, unknown>) => {
    jsonProps(props);
    return null;
  },
}));

import SectionEditor from '../SectionEditor';
import type { SectionEditorContext, SectionEditorController } from '../SectionEditor';

const INVOICE = {
  $id: 'Invoice',
  type: 'object',
  $defs: {
    LineItem: { type: 'object', properties: { Description: { type: 'string' }, Amount: { type: 'number' } }, required: ['Amount'] },
  },
  properties: {
    InvoiceNumber: { type: 'string' },
    DueDate: { type: 'string' },
    LineItems: { type: 'array', minItems: 1, maxItems: 3, items: { $ref: '#/$defs/LineItem' } },
  },
  required: ['InvoiceNumber'],
};
const CONFIG = { classes: [INVOICE] };

const LOADED = {
  document_class: { type: 'Invoice' },
  inference_result: {
    InvoiceNumber: 'INV-1',
    LineItems: [
      { Description: 'Widget', Amount: 5 },
      { Description: 'Gadget', Amount: 7 },
    ],
  },
};

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const setup = async (props: Partial<React.ComponentProps<typeof SectionEditor>> = {}, loaded: Record<string, unknown> = LOADED) => {
  const onSave = vi.fn(async (_id: string, _data: Record<string, unknown>) => undefined);
  const controller: { current: SectionEditorController | null } = { current: null };
  let ctx: SectionEditorContext | null = null;
  render(
    <SectionEditor
      objectKey="set/input/doc.pdf"
      sections={[{ sectionId: '1', documentClass: 'Invoice', resultUri: 's3://b/r', pageIds: [] }]}
      pages={[]}
      isReadOnly={false}
      loadSection={async () => ({ data: JSON.parse(JSON.stringify(loaded)), raw: JSON.stringify(loaded) })}
      onSave={onSave}
      controllerRef={controller}
      mergedConfig={CONFIG}
      structureEdits
      headerExtras={(c) => {
        ctx = c;
        return null;
      }}
      {...props}
    />,
    { wrapper: English },
  );
  await waitFor(() => expect(ctx?.data).not.toBeNull());
  await waitFor(() => expect(screen.queryAllByText(/^Document Data/).length).toBeGreaterThan(0));
  const save = async () => {
    let ok = false;
    await act(async () => {
      ok = await controller.current!.save();
    });
    return ok;
  };
  return { onSave, save, ctx: () => ctx!, controller };
};

const button = (label: string) =>
  createWrapper(document.body)
    .findAllButtons()
    .find((b) => b.getElement().getAttribute('aria-label') === label);
const lineItems = (data: Record<string, unknown> | null) =>
  ((data?.inference_result as Record<string, unknown>).LineItems as unknown[]) ?? [];

describe('SectionEditor structure edits', () => {
  it('adds an empty item shaped by the schema, and Save sends it', async () => {
    const { onSave, save, ctx } = await setup();
    act(() => button('Add an item to LineItems')!.click());
    expect(lineItems(ctx().data)).toEqual([
      { Description: 'Widget', Amount: 5 },
      { Description: 'Gadget', Amount: 7 },
      { Description: null, Amount: null },
    ]);
    expect(await save()).toBe(true);
    expect(lineItems(onSave.mock.calls[0][1])).toHaveLength(3);
  });

  it('saves an amount typed into an added item as a number', async () => {
    const { onSave, save } = await setup();
    act(() => button('Add an item to LineItems')!.click());
    const amount = createWrapper(document.querySelector('[data-field-path="LineItems[2].Amount"]') as HTMLElement).findInput()!;
    act(() => amount.setInputValue('12.50'));
    expect(await save()).toBe(true);
    expect(lineItems(onSave.mock.calls[0][1])[2]).toEqual({ Description: null, Amount: 12.5 });
  });

  it('removes the chosen item', async () => {
    const { onSave, save, ctx } = await setup();
    act(() => button('Remove item 1 of LineItems')!.click());
    expect(lineItems(ctx().data)).toEqual([{ Description: 'Gadget', Amount: 7 }]);
    expect(await save()).toBe(true);
    expect(lineItems(onSave.mock.calls[0][1])).toEqual([{ Description: 'Gadget', Amount: 7 }]);
  });

  it('disables remove at minItems and Add item at maxItems, saying why', async () => {
    await setup();
    act(() => button('Remove item 1 of LineItems')!.click());
    const remove = button('Remove item 1 of LineItems')!;
    expect(remove.isDisabled()).toBe(true);
    act(() => button('Add an item to LineItems')!.click());
    act(() => button('Add an item to LineItems')!.click());
    expect(button('Add an item to LineItems')!.isDisabled()).toBe(true);
    expect(document.body.textContent).not.toContain('Remove item 4 of LineItems');
    act(() => {
      button('Add an item to LineItems')!.focus();
    });
    await waitFor(() => expect(document.body.textContent).toContain('The class schema allows at most 3 items in this list.'));
  });

  it('adds a schema field the extraction left out', async () => {
    const { onSave, save, ctx } = await setup();
    const menu = createWrapper(document.body)
      .findAllButtonDropdowns()
      .find((d) => d.findNativeButton().getElement().getAttribute('aria-label') === 'Add a field to Document Data')!;
    act(() => menu.openDropdown());
    expect(menu.findItems().map((i) => i.getElement().textContent)).toEqual(['DueDate']);
    act(() => menu.findItemById('DueDate')!.click());
    expect((ctx().data!.inference_result as Record<string, unknown>).DueDate).toBeNull();
    expect(await save()).toBe(true);
    expect(onSave.mock.calls[0][1].inference_result).toHaveProperty('DueDate', null);
  });

  it('fills an empty list the extraction returned as null', async () => {
    const { ctx } = await setup({}, { ...LOADED, inference_result: { InvoiceNumber: 'INV-1', LineItems: null } });
    act(() => button('Add an item to LineItems')!.click());
    expect(lineItems(ctx().data)).toEqual([{ Description: null, Amount: null }]);
  });

  it('offers nothing without structureEdits, as in review and direct edit', async () => {
    await setup({ structureEdits: false });
    expect(button('Add an item to LineItems')).toBeUndefined();
    expect(button('Remove item 1 of LineItems')).toBeUndefined();
    expect(screen.queryByText('Add field')).toBeNull();
  });

  it('offers nothing read-only', async () => {
    await setup({ isReadOnly: true });
    expect(button('Add an item to LineItems')).toBeUndefined();
    expect(screen.queryByText('Add field')).toBeNull();
  });

  it('refuses a save that breaks the schema, naming the problems, and sends nothing', async () => {
    const { onSave, save, ctx } = await setup();
    // As the JSON Editor tab can: an empty list and the required field removed.
    act(() => ctx().setData({ ...ctx().data!, inference_result: { LineItems: [] } }));
    expect(await save()).toBe(false);
    expect(onSave).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain(
      'Not saved: these labels no longer fit the Invoice schema: the section is missing the required field InvoiceNumber and LineItems needs at least 1 item.',
    );
  });

  it('keeps saving labels that already broke the schema when the edit adds nothing new', async () => {
    const { onSave, save, ctx } = await setup({}, { ...LOADED, inference_result: { LineItems: [{ Description: 'x' }] } });
    act(() => ctx().setData({ ...ctx().data!, inference_result: { LineItems: [{ Description: 'y' }] } }));
    expect(await save()).toBe(true);
    expect(onSave).toHaveBeenCalledTimes(1);
  });

  it('offers Add field on a section whose extraction returned no fields', async () => {
    const { ctx } = await setup({}, { document_class: { type: 'Invoice' }, inference_result: {} });
    const menu = createWrapper(document.body)
      .findAllButtonDropdowns()
      .find((d) => d.findNativeButton().getElement().getAttribute('aria-label') === 'Add a field to Document Data')!;
    act(() => menu.openDropdown());
    expect(menu.findItems().map((i) => i.getElement().textContent)).toEqual(['InvoiceNumber', 'DueDate', 'LineItems']);
    act(() => menu.findItemById('LineItems')!.click());
    expect(lineItems(ctx().data)).toEqual([{ Description: null, Amount: null }]);
  });

  it('offers the controls on an empty section even when the document opened filtered', async () => {
    await setup({ defaultFilter: 'confidence-alerts' }, { document_class: { type: 'Invoice' }, inference_result: {} });
    expect(screen.queryByText('Add field')).not.toBeNull();
    expect(document.body.textContent).not.toContain('are shown when Show Fields is set to All fields');
  });

  it('keeps the controls and the new field in view after the first edit to an empty section opened filtered', async () => {
    const { ctx } = await setup({ defaultFilter: 'confidence-alerts' }, { document_class: { type: 'Invoice' }, inference_result: {} });
    const menu = () =>
      createWrapper(document.body)
        .findAllButtonDropdowns()
        .find((d) => d.findNativeButton().getElement().getAttribute('aria-label') === 'Add a field to Document Data');
    act(() => menu()!.openDropdown());
    act(() => menu()!.findItemById('InvoiceNumber')!.click());
    expect(ctx().data!.inference_result).toEqual({ InvoiceNumber: null });
    // The section now has a field: the filter was cleared, so it and Add field stay.
    expect(document.querySelector('[data-field-path="InvoiceNumber"]')).not.toBeNull();
    expect(menu()).toBeDefined();
  });

  it('fills in a section that has no inference_result at all', async () => {
    const { ctx } = await setup({}, { document_class: { type: 'Invoice' } });
    act(() => button('Add the fields of Document Data')!.click());
    expect(ctx().data!.inference_result).toEqual({
      InvoiceNumber: null,
      DueDate: null,
      LineItems: [{ Description: null, Amount: null }],
    });
  });

  it('says where the controls went while a Show Fields filter hides them', async () => {
    await setup({ defaultFilter: 'confidence-alerts' });
    expect(button('Add an item to LineItems')).toBeUndefined();
    expect(document.body.textContent).toContain(
      'Add item, the remove buttons and Add field are shown when Show Fields is set to All fields.',
    );
  });

  it('clears a refused save once the edits are discarded', async () => {
    const { save, ctx, controller } = await setup();
    act(() => ctx().setData({ ...ctx().data!, inference_result: { LineItems: [] } }));
    expect(await save()).toBe(false);
    expect(document.body.textContent).toContain('Not saved:');
    act(() => controller.current!.discard());
    expect(document.body.textContent).not.toContain('Not saved:');
  });

  it('saves an amount typed into an item added after another was removed as a number', async () => {
    const { onSave, save } = await setup();
    act(() => button('Remove item 1 of LineItems')!.click());
    act(() => button('Add an item to LineItems')!.click());
    // The new item is at index 1, which held Gadget's amount when the section loaded.
    const amount = createWrapper(document.querySelector('[data-field-path="LineItems[1].Amount"]') as HTMLElement).findInput()!;
    act(() => amount.setInputValue('8'));
    expect(await save()).toBe(true);
    expect(lineItems(onSave.mock.calls[0][1])).toEqual([
      { Description: 'Gadget', Amount: 7 },
      { Description: null, Amount: 8 },
    ]);
  });

  it.each([
    ['no configuration', undefined],
    ['a class whose fields are not readable', { classes: [{ name: 'Invoice', attributes: [{ name: 'InvoiceNumber' }] }] }],
  ])('says why the controls are missing when the class schema cannot be read (%s)', async (_case, mergedConfig) => {
    await setup({ mergedConfig });
    expect(button('Add an item to LineItems')).toBeUndefined();
    expect(document.body.textContent).toContain(
      'Add item, the remove buttons and Add field need the Invoice schema, which is not available here',
    );
  });

  it('names a reference the class schema does not define, and offers no Add item below it (#2996)', async () => {
    const dangling = {
      ...INVOICE,
      properties: { ...INVOICE.properties, LineItems: { type: 'array', items: { $ref: '#/$defs/LineItm' } } },
    };
    await setup({ mergedConfig: { classes: [dangling] } });
    expect(button('Add an item to LineItems')).toBeUndefined();
    expect(document.body.textContent).toContain(
      'The Invoice schema refers to #/$defs/LineItm, which it does not define, so the fields there offer no Add item or Add field',
    );
  });

  it('warns about no reference when every one resolves', async () => {
    await setup();
    expect(document.body.textContent).not.toContain('which it does not define');
  });

  it('keeps track of an added item when an item above it is removed', async () => {
    const { onSave, save } = await setup();
    act(() => button('Add an item to LineItems')!.click());
    act(() => button('Remove item 1 of LineItems')!.click());
    const amount = createWrapper(document.querySelector('[data-field-path="LineItems[1].Amount"]') as HTMLElement).findInput()!;
    act(() => amount.setInputValue('4.25'));
    expect(await save()).toBe(true);
    expect(lineItems(onSave.mock.calls[0][1])[1]).toEqual({ Description: null, Amount: 4.25 });
  });

  it('clears a refused save once a structure edit changes the labels', async () => {
    const { save, ctx } = await setup();
    act(() => ctx().setData({ ...ctx().data!, inference_result: { InvoiceNumber: 'INV-1', LineItems: [] } }));
    expect(await save()).toBe(false);
    expect(document.body.textContent).toContain('Not saved:');
    act(() => button('Add an item to LineItems')!.click());
    expect(document.body.textContent).not.toContain('Not saved:');
  });

  it('forgets the removals once the JSON Editor tab replaces the result', async () => {
    const loaded = {
      document_class: { type: 'Invoice' },
      inference_result: {
        InvoiceNumber: 'INV-1',
        LineItems: [
          { Description: 'A', Amount: null },
          { Description: 'B', Amount: '1' },
        ],
      },
    };
    const { onSave, save, ctx } = await setup({}, loaded);
    act(() => button('Remove item 1 of LineItems')!.click());
    // The JSON Editor tab puts the original rows back.
    act(() => createWrapper(document.body).findTabs()!.findTabLinkById('json')!.click());
    const props = jsonProps.mock.calls[jsonProps.mock.calls.length - 1][0] as { onPredictionChange: (d: unknown) => void };
    act(() => props.onPredictionChange(JSON.parse(JSON.stringify(loaded))));
    expect(lineItems(ctx().data)).toHaveLength(2);
    // Change something else so there is a save to make.
    act(() => ctx().setData({ ...ctx().data!, inference_result: { ...(ctx().data!.inference_result as object), InvoiceNumber: 'INV-2' } }));
    expect(await save()).toBe(true);
    // B's '1' is compared with its own loaded value and kept as the labels held it.
    expect(lineItems(onSave.mock.calls[0][1])[1]).toEqual({ Description: 'B', Amount: '1' });
  });

  it('types a value typed into a nested row after items above it, in both lists, were removed', async () => {
    const GROUPS = {
      $id: 'Invoice',
      type: 'object',
      properties: {
        Groups: {
          type: 'array',
          items: {
            type: 'object',
            properties: { Items: { type: 'array', items: { type: 'object', properties: { Amount: { type: 'number' } } } } },
          },
        },
      },
    };
    const loaded = {
      document_class: { type: 'Invoice' },
      inference_result: { Groups: [{ Items: [{ Amount: 1 }] }, { Items: [{ Amount: 2 }, { Amount: null }] }] },
    };
    const { onSave, save } = await setup({ mergedConfig: { classes: [GROUPS] } }, loaded);
    const removeButtons = (label: string) =>
      createWrapper(document.body)
        .findAllButtons()
        .filter((b) => b.getElement().getAttribute('aria-label') === label);
    // Each nested list is named by its path, so the two are told apart.
    expect(removeButtons('Remove item 1 of Groups[0].Items')).toHaveLength(1);
    act(() => removeButtons('Remove item 1 of Groups[1].Items')[0].click());
    act(() => removeButtons('Remove item 1 of Groups')[0].click());
    const amount = createWrapper(document.querySelector('[data-field-path="Groups[0].Items[0].Amount"]') as HTMLElement).findInput()!;
    act(() => amount.setInputValue('12.50'));
    expect(await save()).toBe(true);
    expect(onSave.mock.calls[0][1].inference_result).toEqual({ Groups: [{ Items: [{ Amount: 12.5 }] }] });
  });

  it("moves focus to the remove button of the item that took the removed one's place", async () => {
    await setup();
    act(() => button('Remove item 1 of LineItems')!.click());
    await waitFor(() => expect(document.activeElement?.getAttribute('aria-label')).toBe('Remove item 1 of LineItems'));
  });

  it("lets a refused save's message be dismissed", async () => {
    const { save, ctx } = await setup();
    act(() => ctx().setData({ ...ctx().data!, inference_result: { LineItems: [] } }));
    expect(await save()).toBe(false);
    const alert = createWrapper(document.body)
      .findAllAlerts()
      .find((a) => (a.getElement().textContent ?? '').includes('Not saved:'))!;
    act(() => alert.findDismissButton()!.click());
    expect(document.body.textContent).not.toContain('Not saved:');
  });

  it('tells the empty-section slot whether the controls are offered', async () => {
    const seen: boolean[] = [];
    const slot = (c: SectionEditorContext) => {
      seen.push(c.structureEditable);
      return <span>Document Data (slot)</span>;
    };
    await setup({ emptyFieldsSlot: slot }, { document_class: { type: 'Invoice' }, inference_result: {} });
    expect(seen[seen.length - 1]).toBe(true);
    seen.length = 0;
    cleanup();
    await setup({ emptyFieldsSlot: slot, mergedConfig: undefined }, { document_class: { type: 'Invoice' }, inference_result: {} });
    expect(seen[seen.length - 1]).toBe(false);
  });

  it('names the first five problems of a refused save and counts the rest', async () => {
    const { save, ctx } = await setup();
    const rows = Array.from({ length: 3 }, () => ({ Description: 'x' }));
    // Nine problems: the missing InvoiceNumber, seven rows (over maxItems 3) and an Amount missing from each.
    act(() => ctx().setData({ ...ctx().data!, inference_result: { LineItems: [...rows, { Description: 'y' }, ...rows] } }));
    expect(await save()).toBe(false);
    const text = document.body.textContent ?? '';
    expect(text).toContain('Not saved:');
    expect(text).toContain('and 4 more problems.');
  });

  it('forgets the removals once a slot replaces the working copy', async () => {
    const loaded = {
      document_class: { type: 'Invoice' },
      inference_result: {
        InvoiceNumber: 'INV-1',
        LineItems: [
          { Description: 'A', Amount: null },
          { Description: 'B', Amount: '1' },
        ],
      },
    };
    const { onSave, save, ctx } = await setup({}, loaded);
    act(() => button('Remove item 1 of LineItems')!.click());
    act(() =>
      ctx().setData({ ...JSON.parse(JSON.stringify(loaded)), inference_result: { ...loaded.inference_result, InvoiceNumber: 'INV-2' } }),
    );
    expect(await save()).toBe(true);
    expect(lineItems(onSave.mock.calls[0][1])[1]).toEqual({ Description: 'B', Amount: '1' });
  });

  it('names the Add field menu of a list row by its path', async () => {
    await setup({}, { ...LOADED, inference_result: { InvoiceNumber: 'INV-1', LineItems: [{ Amount: 5 }] } });
    const names = createWrapper(document.body)
      .findAllButtonDropdowns()
      .map((d) => d.findNativeButton().getElement().getAttribute('aria-label'));
    expect(names).toContain('Add a field to LineItems[0]');
  });

  it('names the fill button of an empty list in a row by its path', async () => {
    const ROWS = {
      $id: 'Invoice',
      type: 'object',
      properties: {
        Groups: {
          type: 'array',
          items: {
            type: 'object',
            properties: { Items: { type: 'array', items: { type: 'object', properties: { A: { type: 'string' } } } } },
          },
        },
      },
    };
    await setup(
      { mergedConfig: { classes: [ROWS] } },
      { document_class: { type: 'Invoice' }, inference_result: { Groups: [{ Items: null }, { Items: null }] } },
    );
    expect(button('Add an item to Groups[0].Items')).toBeDefined();
    expect(button('Add an item to Groups[1].Items')).toBeDefined();
  });
});
