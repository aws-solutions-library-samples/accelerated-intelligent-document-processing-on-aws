// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What a screen reader hears while a routing rule is dragged by keyboard on the Routing Rules tab:
 * the instructions on the drag handle and the announcements (picked up, over a place, dropped,
 * cancelled). Rules are named by their id and places by position, never by dnd-kit's internal ids.
 * Under fr-CA with a marked catalog the same text comes from the catalog.
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
const listReviewQueues = vi.fn();
vi.mock('../../review-queues/reviewer-assignment', () => ({ listReviewQueues: () => listReviewQueues() }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../common/download-func', () => ({ exportToTextFile: vi.fn() }));

import RoutingLayout from '../RoutingLayout';
import type { RoutingAction, RoutingRule } from '../routing-types';

const toQueue = (queue: string): RoutingAction[] => [{ type: 'review_queue', queue }];
const rule = (id: string): RoutingRule => ({
  id,
  label: `Label of ${id}`,
  enabled: true,
  conditions: [{ input: 'missing_required_field_count', path: '', aggregate: 'any', test: '> 0' }],
  actions: toQueue('default'),
  reason: '',
});
const RULES = ['first-rule', 'second-rule', 'third-rule'].map(rule);

const routing = {
  tables: [
    {
      id: 'review-routing',
      stage: 'after_policy_rule_validation',
      hit_policy: 'FIRST',
      engine: 'builtin',
      rules: RULES,
      default_outcome: { actions: [], reason: '' },
    },
  ],
  max_consecutive_placements: 3,
};

const tab = (
  <RoutingLayout
    routing={routing}
    onChange={vi.fn()}
    readOnly={false}
    reviewRoutingEnabled
    policyRuleValidationEnabled
    onOpenProcessingSettings={vi.fn()}
    defaults={routing}
    profileName="claims"
  />
);

beforeEach(() => {
  listReviewQueues.mockReset().mockResolvedValue([{ id: 'default', name: 'Default', isDefaultQueue: true, enabled: true }]);
});

beforeAll(() => {
  // jsdom has no layout: dnd-kit scrolls the dragged element into view.
  Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
  stopListening.splice(0).forEach((stop) => stop());
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const handle = (id: string): HTMLElement => screen.getByRole('button', { name: new RegExp(`^Reorder routing rule ${id}\\.`) });
const live = (): string => document.querySelector('[role="status"][aria-live="assertive"]')?.textContent ?? '';
const instructionsOf = (element: HTMLElement): string =>
  document.getElementById(element.getAttribute('aria-describedby') ?? '')?.textContent ?? '';
/** Every text the live region held, in order: dnd-kit announces the pick-up and then where it is. */
const listen = (): string[] => {
  const heard: string[] = [];
  const read = () => {
    const text = live();
    if (text && heard[heard.length - 1] !== text) heard.push(text);
  };
  new MutationObserver(read).observe(document.body, { subtree: true, childList: true, characterData: true });
  const timer = window.setInterval(read, 1);
  stopListening.push(() => window.clearInterval(timer));
  return heard;
};
const stopListening: Array<() => void> = [];
const key = (element: HTMLElement, code: string) => act(() => void fireEvent.keyDown(element, { code, key: code }));

describe('the routing rules table drag text, in English', () => {
  it('names the handle\'s role in the UI language, not dnd-kit\'s "sortable"', async () => {
    render(<IntlProvider locale="en">{tab}</IntlProvider>);
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
    for (const id of ['first-rule', 'second-rule', 'third-rule'])
      expect(handle(id).getAttribute('aria-roledescription')).toBe('sortable routing rule');
  });

  it('reads the instructions on the handle and names the rule by its id, never by an internal id', async () => {
    render(<IntlProvider locale="en">{tab}</IntlProvider>);
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
    const first = handle('first-rule');
    expect(instructionsOf(first)).toBe(
      "To pick up a routing rule, press the space bar or Enter. While you hold it, press the up and down arrow keys to move it, then press the space bar or Enter to drop it, or Escape to cancel. Each rule's menu also has Move up and Move down.",
    );

    const heard = listen();
    first.focus();
    key(first, 'Space');
    // The pick-up and the first "is over" are announced in one tick; the live region keeps the last.
    await waitFor(() =>
      expect(heard).toContain('Routing rule first-rule is over its own place, position 1 of 3. Dropping it here moves nothing.'),
    );
    key(first, 'Escape');
    await waitFor(() => expect(heard).toContain('Moving routing rule first-rule was cancelled. It stays at position 1 of 3.'));
    expect(heard.join(' ')).not.toMatch(/sortable|draggable/);
  });

  it('says that a drop on its own place moves nothing', async () => {
    render(<IntlProvider locale="en">{tab}</IntlProvider>);
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
    const first = handle('first-rule');
    const heard = listen();
    first.focus();
    key(first, 'Space');
    await waitFor(() => expect(heard.length).toBeGreaterThan(0));
    key(first, 'Space');
    await waitFor(() => expect(heard).toContain('Dropped routing rule first-rule where it was, at position 1 of 3. Nothing moved.'));
  });
});

describe('the drag text with several tables', () => {
  it("counts the places of the dragged rule's own table", async () => {
    const hook = { ...routing.tables[0], id: 'after-ocr', stage: 'post_ocr', rules: [rule('poor-scan'), rule('no-text')] };
    const several = { ...routing, tables: [hook, ...routing.tables] };
    render(<IntlProvider locale="en">{React.cloneElement(tab, { routing: several })}</IntlProvider>);
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
    // Each table has a live region of its own.
    const heard = () => Array.from(document.querySelectorAll('[role="status"][aria-live="assertive"]'), (region) => region.textContent);

    for (const [id, place, total] of [
      ['no-text', '2 of 2', 'of 2'],
      ['third-rule', '3 of 3', 'of 3'],
    ]) {
      handle(id).focus();
      key(handle(id), 'Space');
      // With no layout in jsdom, the first rule of the dragged rule's table is the nearest place.
      await waitFor(() =>
        expect(heard()).toContain(`Routing rule ${id} is over position 1 ${total}. Dropping it here moves it to that position.`),
      );
      key(handle(id), 'Escape');
      await waitFor(() => expect(heard()).toContain(`Moving routing rule ${id} was cancelled. It stays at position ${place}.`));
    }
  });
});

describe('the routing rules table drag text under fr-CA', () => {
  it('comes from the catalog', async () => {
    renderWithIntl(tab, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() });
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
    const first = await screen.findByRole('button', { name: /^⟦Reorder routing rule ⟧first-rule/ });
    await waitFor(() => expect(instructionsOf(first)).toMatch(/^⟦To pick up a routing rule/));
    expect(first.getAttribute('aria-roledescription')).toBe('⟦sortable routing rule⟧');
    // Every rule's handle: its name and its role description come from the catalog; the rule id is data.
    for (const ruleHandle of screen.getAllByRole('button', { name: /^⟦Reorder routing rule ⟧/ }))
      expect(
        textOutsideCatalog(ruleHandle, {
          allowed: ['first-rule', 'second-rule', 'third-rule'],
          attributes: ['aria-label', 'aria-roledescription'],
        }),
      ).toEqual([]);
    const heard = listen();
    first.focus();
    key(first, 'Space');
    await waitFor(() =>
      expect(heard.at(-1)).toBe('⟦Routing rule ⟧first-rule⟦ is over its own place, position ⟧1⟦ of ⟧3⟦. Dropping it here moves nothing.⟧'),
    );
    key(first, 'Escape');
    await waitFor(() => expect(heard.at(-1)).toMatch(/^⟦Moving routing rule ⟧first-rule⟦ was cancelled\./));
  });
});
