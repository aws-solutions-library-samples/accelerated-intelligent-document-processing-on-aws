// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Every sentence of the page board's screen-reader drag text, from `pageBoardDragAccessibility`
 * called directly with the `{ active, over }` dnd-kit hands each callback: in a browser the live
 * region keeps only the last of the pick-up and the first "is over", and jsdom has no layout to move
 * over another page, so the rendered tests cannot reach them all. English, then fr-CA with the
 * marked catalog (every word from the catalog, the numbers as data).
 */

import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { pageBoardDragAccessibility } from '../PageGroupingEditor';

const en = createIntl({ locale: 'en', defaultLocale: 'en' });
const fr = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: markedCatalog() as Record<string, MessageFormatElement[]> });

/** A dragged page, as `useDraggable` carries it. */
const page = (pageId: number) => ({ id: `page-${pageId}`, data: { current: { pageId, fromSectionId: '1' } } });
/** A drop on a page card (before it) or on a section's column. */
const beforePage = (pageId: number, sectionId: string) => ({
  id: `before-page-${pageId}`,
  data: { current: { sectionId, beforePageId: pageId } },
});
const column = (sectionId: string) => ({ id: `section-${sectionId}`, data: { current: { sectionId } } });

// dnd-kit's event objects carry rects and more; the callbacks read only `active` and `over`.
type Callbacks = ReturnType<typeof pageBoardDragAccessibility>['announcements'];
const say = (
  intl: typeof en,
  selected: number[],
  name: keyof Callbacks,
  active: ReturnType<typeof page>,
  over: ReturnType<typeof column> | null = null,
): string | undefined =>
  (pageBoardDragAccessibility(intl, new Set(selected)).announcements[name] as (event: unknown) => string | undefined)({ active, over });

describe('the page board drag text in English', () => {
  it('reads the instructions', () => {
    expect(pageBoardDragAccessibility(en, new Set()).screenReaderInstructions.draggable).toBe(
      "To pick up a page, press the space bar or Enter. While you hold it, press the arrow keys to move it over another page or section, then press the space bar or Enter to drop it, or Escape to cancel. Each page's menu also moves it.",
    );
  });

  it('picks up a page alone, and with 1 and 2 other selected pages', () => {
    expect(say(en, [], 'onDragStart', page(3))).toBe('Picked up page 3.');
    expect(say(en, [3], 'onDragStart', page(3))).toBe('Picked up page 3.');
    expect(say(en, [3, 4], 'onDragStart', page(3))).toBe('Picked up page 3. 1 other selected page moves with it.');
    expect(say(en, [2, 3, 4], 'onDragStart', page(3))).toBe('Picked up page 3. 2 other selected pages move with it.');
    // A selection the dragged page is not part of does not move with it.
    expect(say(en, [1, 2], 'onDragStart', page(3))).toBe('Picked up page 3.');
  });

  it('says where a drop would put the page', () => {
    expect(say(en, [], 'onDragOver', page(3), beforePage(1, '1'))).toBe(
      'Page 3 is over page 1 in section 1. Dropping it here puts it before page 1.',
    );
    expect(say(en, [3, 4], 'onDragOver', page(3), beforePage(1, '1'))).toBe(
      'Page 3 is over page 1 in section 1. Dropping it here puts it before page 1. 1 other selected page moves with it.',
    );
    expect(say(en, [], 'onDragOver', page(3), column('1'))).toBe(
      'Page 3 is over section 1. Dropping it here puts it in that section in document order.',
    );
    // Over itself, or over a page that moves with it: no anchor, so document order.
    expect(say(en, [], 'onDragOver', page(3), beforePage(3, '2'))).toBe(
      'Page 3 is over section 2. Dropping it here puts it in that section in document order.',
    );
    expect(say(en, [3, 4], 'onDragOver', page(3), beforePage(4, '2'))).toBe(
      'Page 3 is over section 2. Dropping it here puts it in that section in document order. 1 other selected page moves with it.',
    );
    expect(say(en, [], 'onDragOver', page(3), null)).toBe('Page 3 is not over a place where it can be dropped.');
  });

  it('says what a drop did', () => {
    expect(say(en, [], 'onDragEnd', page(3), beforePage(1, '1'))).toBe('Dropped page 3 before page 1 in section 1.');
    expect(say(en, [2, 3, 4], 'onDragEnd', page(3), beforePage(1, '1'))).toBe(
      'Dropped page 3 before page 1 in section 1. 2 other selected pages moved with it.',
    );
    expect(say(en, [], 'onDragEnd', page(3), column('2'))).toBe('Dropped page 3 in section 2, in document order.');
    expect(say(en, [3, 4], 'onDragEnd', page(3), column('2'))).toBe(
      'Dropped page 3 in section 2, in document order. 1 other selected page moved with it.',
    );
    expect(say(en, [], 'onDragEnd', page(3), null)).toBe('Dropped page 3 outside any section. Nothing moved.');
  });

  it('says a cancel moved nothing', () => {
    expect(say(en, [], 'onDragCancel', page(3))).toBe('Moving page 3 was cancelled. Nothing moved.');
  });
});

describe('the page board drag text under fr-CA', () => {
  // With no other selected page the plural is empty; the space before it stays inside the marked
  // run here, and is trimmed from the real text.
  it('words every sentence from the catalog', () => {
    expect(pageBoardDragAccessibility(fr, new Set()).screenReaderInstructions.draggable).toMatch(/^⟦To pick up a page.*⟧$/);
    expect(say(fr, [], 'onDragStart', page(3))).toBe('⟦Picked up page ⟧3⟦. ⟧');
    expect(say(fr, [3, 4], 'onDragStart', page(3))).toBe('⟦Picked up page ⟧3⟦. ⟧1⟦ other selected page moves with it.⟧');
    expect(say(fr, [2, 3, 4], 'onDragStart', page(3))).toBe('⟦Picked up page ⟧3⟦. ⟧2⟦ other selected pages move with it.⟧');
    expect(say(fr, [], 'onDragOver', page(3), beforePage(1, '1'))).toBe(
      '⟦Page ⟧3⟦ is over page ⟧1⟦ in section ⟧1⟦. Dropping it here puts it before page ⟧1⟦. ⟧',
    );
    expect(say(fr, [], 'onDragOver', page(3), column('1'))).toBe(
      '⟦Page ⟧3⟦ is over section ⟧1⟦. Dropping it here puts it in that section in document order. ⟧',
    );
    expect(say(fr, [], 'onDragOver', page(3), null)).toBe('⟦Page ⟧3⟦ is not over a place where it can be dropped.⟧');
    expect(say(fr, [], 'onDragEnd', page(3), beforePage(1, '1'))).toBe('⟦Dropped page ⟧3⟦ before page ⟧1⟦ in section ⟧1⟦. ⟧');
    expect(say(fr, [], 'onDragEnd', page(3), column('2'))).toBe('⟦Dropped page ⟧3⟦ in section ⟧2⟦, in document order. ⟧');
    expect(say(fr, [], 'onDragEnd', page(3), null)).toBe('⟦Dropped page ⟧3⟦ outside any section. Nothing moved.⟧');
    expect(say(fr, [], 'onDragCancel', page(3))).toBe('⟦Moving page ⟧3⟦ was cancelled. Nothing moved.⟧');
  });
});
