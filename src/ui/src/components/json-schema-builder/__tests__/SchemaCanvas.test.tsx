// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The attribute list of the schema builder (SchemaCanvas) in English: its counts, its empty states and
 * the screen reader text of its drag and drop. A keyboard drag is the one drag jsdom can run, so the
 * list's items are given rectangles one below the other (jsdom measures every box as zero).
 */
import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { DndContextProps } from '@dnd-kit/core';
import SchemaCanvas from '../SchemaCanvas';
import { dragHandle, listenToAnnouncements, stubItemRects } from './schemaCanvasTestUtils';

// dnd-kit announces "over" in the same pass as "picked up", so the live region only ever shows the
// "over" text: the announcements are also read from the props the list gives the DndContext.
const seen = vi.hoisted(() => ({ accessibility: undefined as DndContextProps['accessibility'] }));
vi.mock('@dnd-kit/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@dnd-kit/core')>();
  return {
    ...actual,
    DndContext: (props: DndContextProps) => {
      seen.accessibility = props.accessibility;
      return React.createElement(actual.DndContext, props);
    },
  };
});

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const NAMES = ['Alpha', 'Beta', 'Gamma'];
const selectedClass = (names: string[] = NAMES) => ({
  name: 'Invoice',
  attributes: { properties: Object.fromEntries(names.map((n) => [n, { type: 'string' }])), required: [] as string[] },
});

const renderCanvas = (props: Partial<React.ComponentProps<typeof SchemaCanvas>> = {}) =>
  render(
    <SchemaCanvas selectedClass={selectedClass()} onSelectAttribute={vi.fn()} onRemoveAttribute={vi.fn()} onReorder={vi.fn()} {...props} />,
    {
      wrapper: English,
    },
  );

let restore: () => void = () => undefined;
beforeEach(() => {
  restore = stubItemRects();
});
afterEach(() => restore());

describe('SchemaCanvas in English', () => {
  it('heads the list with its count and says when it is empty', () => {
    const { unmount } = renderCanvas();
    expect(screen.getByText('Attributes (3)')).toBeInTheDocument();
    unmount();
    renderCanvas({ selectedClass: selectedClass([]), isRuleSchema: true, onAddAttribute: vi.fn() });
    expect(screen.getByText('Rules (0)')).toBeInTheDocument();
    expect(screen.getByText('No rules defined yet.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add first rule' })).toBeInTheDocument();
  });

  it('asks for a class when none is selected', () => {
    renderCanvas({ selectedClass: null });
    expect(screen.getByText('No Class Selected')).toBeInTheDocument();
    expect(screen.getByText('Select or create a class to start defining attributes')).toBeInTheDocument();
  });

  it('writes the plural of the composition count', () => {
    for (const [count, text] of [
      [1, '1 schema'],
      [2, '2 schemas'],
      [0, '0 schemas'],
    ] as const) {
      const { unmount } = renderCanvas({
        selectedClass: {
          name: 'Invoice',
          attributes: { properties: { Pick: { oneOf: Array.from({ length: count }, () => ({ type: 'string' })) } as never } },
        },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Expand details' }));
      expect(screen.getByText(/schemas?$/).textContent).toContain(text);
      unmount();
    }
  });

  it('describes the condition with and without an else branch', () => {
    for (const [has, text] of [
      [false, 'Conditional: if/then'],
      [true, 'Conditional: if/then/else'],
    ] as const) {
      const attr = { if: { type: 'string' }, ...(has ? { else: {} } : {}) };
      const { unmount, container } = renderCanvas({
        selectedClass: { name: 'Invoice', attributes: { properties: { Cond: attr as never } } },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Expand details' }));
      expect(container.querySelector('strong')?.parentElement?.textContent).toBe(text);
      unmount();
    }
  });

  it('shows the keyword badges and the screen reader labels', () => {
    renderCanvas({
      selectedClass: {
        name: 'Invoice',
        attributes: {
          properties: { Flags: { type: 'string', readOnly: true, deprecated: true, const: 'x', enum: ['x'] } as never },
          required: ['Flags'],
        },
      },
    });
    for (const text of ['required', 'read-only', 'deprecated', 'const', 'enum']) expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Remove Flags' })).toBeInTheDocument();
  });
});

describe('SchemaCanvas drag and drop screen reader text in English', () => {
  const key = (el: HTMLElement, code: string) => fireEvent.keyDown(el, { key: code === 'Space' ? ' ' : code, code });

  it('names each handle and its role, not dnd-kit\'s "sortable", for attributes and for rules', () => {
    const { unmount } = renderCanvas();
    for (const name of NAMES) {
      const handle = dragHandle(name);
      expect(handle.getAttribute('aria-roledescription')).toBe('sortable attribute');
      expect(handle.getAttribute('aria-label')).toBe(
        `Reorder attribute ${name}. Press space to pick it up, the arrow keys to move it and space to drop it.`,
      );
    }
    unmount();
    renderCanvas({ isRuleSchema: true });
    const rule = dragHandle('Alpha');
    expect(rule.getAttribute('aria-roledescription')).toBe('sortable rule');
    expect(rule.getAttribute('aria-label')).toBe(
      'Reorder rule Alpha. Press space to pick it up, the arrow keys to move it and space to drop it.',
    );
  });

  it('says how to pick up an attribute', () => {
    renderCanvas();
    const handle = dragHandle('Alpha');
    const instructions = document.getElementById(handle.getAttribute('aria-describedby')!);
    expect(instructions?.textContent).toBe(
      'To pick up an attribute, press the space bar or Enter. While dragging, use the up and down arrow keys to move the attribute in the list. Press the space bar or Enter again to drop it in its new position, or press Escape to cancel.',
    );
  });

  it('announces a move down by one position', async () => {
    const onReorder = vi.fn();
    renderCanvas({ onReorder });
    const heard = listenToAnnouncements();
    const handle = dragHandle('Alpha');
    handle.focus();
    key(handle, 'Space');
    await waitFor(() => expect(heard()).toContain('Attribute Alpha is over position 1 of 3.'));
    key(document.activeElement as HTMLElement, 'ArrowDown');
    await waitFor(() => expect(heard()).toContain('Attribute Alpha is over position 2 of 3.'));
    key(document.activeElement as HTMLElement, 'Space');
    await waitFor(() => expect(heard()).toContain('Dropped attribute Alpha. It is now at position 2 of 3.'));
    expect(onReorder).toHaveBeenCalledWith(0, 1);
  });

  it('announces a cancel and, on the Policy Schema tab, names a rule', async () => {
    const onReorder = vi.fn();
    renderCanvas({ onReorder, isRuleSchema: true });
    const heard = listenToAnnouncements();
    const handle = dragHandle('Beta');
    expect(document.getElementById(handle.getAttribute('aria-describedby')!)?.textContent).toMatch(/^To pick up a rule,/);
    handle.focus();
    key(handle, 'Space');
    await waitFor(() => expect(heard()).toContain('Rule Beta is over position 2 of 3.'));
    key(document.activeElement as HTMLElement, 'Escape');
    await waitFor(() => expect(heard()).toContain('Move cancelled. Rule Beta stays at position 2 of 3.'));
    expect(onReorder).not.toHaveBeenCalled();
  });

  it('announces a drop where the item was', async () => {
    const onReorder = vi.fn();
    renderCanvas({ onReorder });
    const heard = listenToAnnouncements();
    const handle = dragHandle('Gamma');
    handle.focus();
    key(handle, 'Space');
    await waitFor(() => expect(heard()).toContain('Attribute Gamma is over position 3 of 3.'));
    key(document.activeElement as HTMLElement, 'Space');
    await waitFor(() => expect(heard()).toContain('Dropped attribute Gamma where it was. It stays at position 3 of 3.'));
    expect(onReorder).not.toHaveBeenCalled();
  });

  it('words every drag event, with the item and its place in the list', () => {
    renderCanvas();
    const a = seen.accessibility!.announcements!;
    const active = { id: 'Beta' } as never;
    const over = (id: string) => ({ id }) as never;
    expect(a.onDragStart!({ active })).toBe('Picked up attribute Beta, position 2 of 3.');
    expect(a.onDragOver!({ active, over: null })).toBe('Attribute Beta is not over a place where it can be dropped.');
    expect(a.onDragEnd!({ active, over: null })).toBe('Dropped attribute Beta outside the list. It stays at position 2 of 3.');
    expect(a.onDragEnd!({ active, over: over('Gamma') })).toBe('Dropped attribute Beta. It is now at position 3 of 3.');
    expect(a.onDragCancel!({ active, over: null })).toBe('Move cancelled. Attribute Beta stays at position 2 of 3.');
  });
});
