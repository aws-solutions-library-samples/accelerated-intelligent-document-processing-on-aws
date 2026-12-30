// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Every sentence of the routing rules table's screen-reader drag text, from
 * `routingRulesDragAccessibility` called directly with the `{ active, over }` dnd-kit hands each
 * callback: jsdom has no layout, so a rendered keyboard drag never moves over another rule. English,
 * then fr-CA with the marked catalog (every word from the catalog; rule ids and numbers as data).
 */

import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { routingRulesDragAccessibility } from '../RoutingTableEditor';
import type { RoutingRule } from '../routing-types';

const en = createIntl({ locale: 'en', defaultLocale: 'en' });
const fr = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: markedCatalog() as Record<string, MessageFormatElement[]> });

const rule = (id: string) => ({ id }) as RoutingRule;
const ROWS = ['claims-over-1000', 'builtin-confidence-alerts', 'w2-no-review'].map((id, index) => ({ key: id, index, rule: rule(id) }));
const item = (key: string) => ({ id: key, data: { current: undefined } });

// dnd-kit's event objects carry rects and more; the callbacks read only `active` and `over`.
type Callbacks = ReturnType<typeof routingRulesDragAccessibility>['announcements'];
const say = (intl: typeof en, name: keyof Callbacks, active: string, over: string | null = null): string | undefined =>
  (routingRulesDragAccessibility(intl, ROWS).announcements[name] as (event: unknown) => string | undefined)({
    active: item(active),
    over: over === null ? null : item(over),
  });

describe('the routing rules drag text in English', () => {
  it('reads the instructions', () => {
    expect(routingRulesDragAccessibility(en, ROWS).screenReaderInstructions.draggable).toBe(
      "To pick up a routing rule, press the space bar or Enter. While you hold it, press the up and down arrow keys to move it, then press the space bar or Enter to drop it, or Escape to cancel. Each rule's menu also has Move up and Move down.",
    );
  });

  it('names the rule by its id and its place by position', () => {
    expect(say(en, 'onDragStart', 'w2-no-review')).toBe('Picked up routing rule w2-no-review, at position 3 of 3.');
    expect(say(en, 'onDragOver', 'w2-no-review', 'claims-over-1000')).toBe(
      'Routing rule w2-no-review is over position 1 of 3. Dropping it here moves it to that position.',
    );
    expect(say(en, 'onDragOver', 'w2-no-review', 'w2-no-review')).toBe(
      'Routing rule w2-no-review is over its own place, position 3 of 3. Dropping it here moves nothing.',
    );
    expect(say(en, 'onDragOver', 'w2-no-review', null)).toBe('Routing rule w2-no-review is not over a place where it can be dropped.');
  });

  it('says what a drop did, and that a cancel moved nothing', () => {
    expect(say(en, 'onDragEnd', 'w2-no-review', 'builtin-confidence-alerts')).toBe(
      'Dropped routing rule w2-no-review. It is now at position 2 of 3.',
    );
    expect(say(en, 'onDragEnd', 'w2-no-review', 'w2-no-review')).toBe(
      'Dropped routing rule w2-no-review where it was, at position 3 of 3. Nothing moved.',
    );
    expect(say(en, 'onDragEnd', 'w2-no-review', null)).toBe(
      'Dropped routing rule w2-no-review outside the list. It stays at position 3 of 3.',
    );
    expect(say(en, 'onDragCancel', 'claims-over-1000')).toBe(
      'Moving routing rule claims-over-1000 was cancelled. It stays at position 1 of 3.',
    );
  });
});

describe('the routing rules drag text under fr-CA', () => {
  it('words every sentence from the catalog', () => {
    expect(routingRulesDragAccessibility(fr, ROWS).screenReaderInstructions.draggable).toMatch(/^⟦To pick up a routing rule.*⟧$/);
    expect(say(fr, 'onDragStart', 'w2-no-review')).toBe('⟦Picked up routing rule ⟧w2-no-review⟦, at position ⟧3⟦ of ⟧3⟦.⟧');
    expect(say(fr, 'onDragOver', 'w2-no-review', 'claims-over-1000')).toBe(
      '⟦Routing rule ⟧w2-no-review⟦ is over position ⟧1⟦ of ⟧3⟦. Dropping it here moves it to that position.⟧',
    );
    expect(say(fr, 'onDragOver', 'w2-no-review', 'w2-no-review')).toBe(
      '⟦Routing rule ⟧w2-no-review⟦ is over its own place, position ⟧3⟦ of ⟧3⟦. Dropping it here moves nothing.⟧',
    );
    expect(say(fr, 'onDragOver', 'w2-no-review', null)).toBe('⟦Routing rule ⟧w2-no-review⟦ is not over a place where it can be dropped.⟧');
    expect(say(fr, 'onDragEnd', 'w2-no-review', 'builtin-confidence-alerts')).toBe(
      '⟦Dropped routing rule ⟧w2-no-review⟦. It is now at position ⟧2⟦ of ⟧3⟦.⟧',
    );
    expect(say(fr, 'onDragEnd', 'w2-no-review', 'w2-no-review')).toBe(
      '⟦Dropped routing rule ⟧w2-no-review⟦ where it was, at position ⟧3⟦ of ⟧3⟦. Nothing moved.⟧',
    );
    expect(say(fr, 'onDragEnd', 'w2-no-review', null)).toBe(
      '⟦Dropped routing rule ⟧w2-no-review⟦ outside the list. It stays at position ⟧3⟦ of ⟧3⟦.⟧',
    );
    expect(say(fr, 'onDragCancel', 'claims-over-1000')).toBe(
      '⟦Moving routing rule ⟧claims-over-1000⟦ was cancelled. It stays at position ⟧1⟦ of ⟧3⟦.⟧',
    );
  });
});
