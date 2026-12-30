// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The drag and drop screen reader text of the attribute and rule list, callback by callback with
 * fake `{ active, over }` objects: dnd-kit announces the pick-up and the first "over" in the same
 * tick (the live region keeps the last) and jsdom has no layout, so the rendered list cannot show
 * every one. English, and `fr-CA` from a marked catalog (names stay as stored).
 */
import { createIntl, type IntlShape } from 'react-intl';
import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { describe, expect, it } from 'vitest';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { buildCanvasAccessibility } from '../SchemaCanvas';

const english = createIntl({ locale: 'en', defaultLocale: 'en' });
const french = createIntl({ locale: 'fr-CA', messages: markedCatalog() as Record<string, MessageFormatElement[]> });

const NAMES = ['Alpha', 'Beta', 'Gamma'];
const item = (id: string) => ({ id }) as never;

const callbacks = (intl: IntlShape, kind: 'attribute' | 'rule') => {
  const { announcements, screenReaderInstructions } = buildCanvasAccessibility(intl, kind, NAMES);
  const args = (active: string, over: string | null) => ({ active: item(active), over: over === null ? null : item(over) }) as never;
  return {
    instructions: screenReaderInstructions.draggable,
    start: (active: string) => announcements.onDragStart!({ active: item(active) } as never),
    over: (active: string, over: string | null) => announcements.onDragOver!(args(active, over)),
    end: (active: string, over: string | null) => announcements.onDragEnd!(args(active, over)),
    cancel: (active: string) => announcements.onDragCancel!(args(active, null)),
  };
};

describe('SchemaCanvas drag announcements in English', () => {
  it('words every callback for an attribute', () => {
    const a = callbacks(english, 'attribute');
    expect(a.instructions).toBe(
      'To pick up an attribute, press the space bar or Enter. While dragging, use the up and down arrow keys to move the attribute in the list. Press the space bar or Enter again to drop it in its new position, or press Escape to cancel.',
    );
    expect(a.start('Beta')).toBe('Picked up attribute Beta, position 2 of 3.');
    expect(a.over('Beta', 'Gamma')).toBe('Attribute Beta is over position 3 of 3.');
    expect(a.over('Beta', 'Beta')).toBe('Attribute Beta is over position 2 of 3.');
    expect(a.over('Beta', null)).toBe('Attribute Beta is not over a place where it can be dropped.');
    expect(a.end('Beta', 'Alpha')).toBe('Dropped attribute Beta. It is now at position 1 of 3.');
    expect(a.end('Beta', 'Beta')).toBe('Dropped attribute Beta where it was. It stays at position 2 of 3.');
    expect(a.end('Beta', null)).toBe('Dropped attribute Beta outside the list. It stays at position 2 of 3.');
    expect(a.cancel('Beta')).toBe('Move cancelled. Attribute Beta stays at position 2 of 3.');
  });

  it('words every callback for a policy rule', () => {
    const r = callbacks(english, 'rule');
    expect(r.instructions).toMatch(
      /^To pick up a rule, press the space bar or Enter\. While dragging, use the up and down arrow keys to move the rule in the list\./,
    );
    expect(r.start('Alpha')).toBe('Picked up rule Alpha, position 1 of 3.');
    expect(r.over('Alpha', 'Beta')).toBe('Rule Alpha is over position 2 of 3.');
    expect(r.over('Alpha', null)).toBe('Rule Alpha is not over a place where it can be dropped.');
    expect(r.end('Alpha', 'Gamma')).toBe('Dropped rule Alpha. It is now at position 3 of 3.');
    expect(r.end('Alpha', 'Alpha')).toBe('Dropped rule Alpha where it was. It stays at position 1 of 3.');
    expect(r.end('Alpha', null)).toBe('Dropped rule Alpha outside the list. It stays at position 1 of 3.');
    expect(r.cancel('Alpha')).toBe('Move cancelled. Rule Alpha stays at position 1 of 3.');
  });

  it('never names an item by anything but its name and place', () => {
    const a = callbacks(english, 'attribute');
    expect(a.start('Gamma')).not.toMatch(/draggable|droppable|sortable|id/i);
  });
});

describe('SchemaCanvas drag announcements under fr-CA', () => {
  it.each([['attribute'], ['rule']] as const)('reads every callback for %s from the catalog, with names and places as data', (kind) => {
    const c = callbacks(french, kind);
    const marked = (text: string) => expect(text).toMatch(/^⟦/);
    marked(c.instructions as string);
    expect(c.start('Beta')).toMatch(/^⟦Picked up [a-z]+ ⟧Beta⟦, position ⟧2⟦ of ⟧3⟦\.⟧$/);
    expect(c.over('Beta', 'Gamma')).toMatch(/⟧Beta⟦ is over position ⟧3⟦ of ⟧3⟦\.⟧$/);
    expect(c.over('Beta', 'Beta')).toMatch(/⟧Beta⟦ is over position ⟧2⟦ of ⟧3⟦\.⟧$/);
    expect(c.over('Beta', null)).toMatch(/⟧Beta⟦ is not over a place where it can be dropped\.⟧$/);
    expect(c.end('Beta', 'Alpha')).toMatch(/⟧Beta⟦\. It is now at position ⟧1⟦ of ⟧3⟦\.⟧$/);
    expect(c.end('Beta', 'Beta')).toMatch(/⟧Beta⟦ where it was\. It stays at position ⟧2⟦ of ⟧3⟦\.⟧$/);
    expect(c.end('Beta', null)).toMatch(/⟧Beta⟦ outside the list\. It stays at position ⟧2⟦ of ⟧3⟦\.⟧$/);
    expect(c.cancel('Beta')).toMatch(/^⟦Move cancelled\. [A-Za-z]+ ⟧Beta⟦ stays at position ⟧2⟦ of ⟧3⟦\.⟧$/);
  });
});
