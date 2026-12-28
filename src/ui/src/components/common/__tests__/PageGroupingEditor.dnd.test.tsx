// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What a screen reader hears while a page is dragged by keyboard on the Edit Page Grouping board:
 * the instructions on the page's thumbnail and the announcements (picked up, over a place, dropped,
 * cancelled). Pages are named by their number and places by "section N" and "page N", never by
 * dnd-kit's internal ids, and a selection that moves with the dragged page is counted. Under fr-CA
 * with a marked catalog the same text comes from the catalog.
 */

import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { IntlProvider } from 'react-intl';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import PageGroupingEditor from '../PageGroupingEditor';
import type { GroupedSection } from '../section-grouping';

const PAGES = [1, 2, 3, 4].map((id) => ({ id, imageUri: `blob:page-${id}` }));
const SECTIONS: GroupedSection[] = [
  { sectionId: '1', documentClass: 'FieldTicket', pageIds: [1, 2] },
  { sectionId: '2', documentClass: 'Invoice', pageIds: [3, 4] },
];

const editor = (
  <PageGroupingEditor
    pages={PAGES}
    sections={SECTIONS}
    classOptions={[
      { label: 'FieldTicket', value: 'FieldTicket' },
      { label: 'Invoice', value: 'Invoice' },
    ]}
    consequence="consequence"
    onSave={vi.fn()}
    onCancel={vi.fn()}
  />
);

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
const thumb = (id: number): HTMLElement => screen.getByRole('button', { name: new RegExp(`^Page ${id}, drag`) });

/*
 * dnd-kit announces the pick-up and, in the same tick, where the item is; the live region keeps
 * the last, so on a keyboard pick-up a screen reader hears the "is over" sentence, which names the
 * page, the place and the selection. The pick-up sentence is heard only when the item is over
 * nothing at once, which a keyboard pick-up never is.
 */
describe('the page board drag text, in English', () => {
  it('names the thumbnail\'s role in the UI language, not dnd-kit\'s "draggable"', () => {
    render(<IntlProvider locale="en">{editor}</IntlProvider>);
    for (const id of [1, 2, 3, 4]) expect(thumb(id).getAttribute('aria-roledescription')).toBe('draggable page');
  });

  it('reads the instructions on the thumbnail', () => {
    render(<IntlProvider locale="en">{editor}</IntlProvider>);
    expect(instructionsOf(thumb(1))).toBe(
      "To pick up a page, press the space bar or Enter. While you hold it, press the arrow keys to move it over another page or section, then press the space bar or Enter to drop it, or Escape to cancel. Each page's menu also moves it.",
    );
  });

  it('announces the page by its number and the place by its section, then the cancel', async () => {
    render(<IntlProvider locale="en">{editor}</IntlProvider>);
    const one = thumb(1);
    const heard = listen();
    one.focus();
    key(one, 'Space');
    await waitFor(() => expect(heard).toContain('Page 1 is over section 1. Dropping it here puts it in that section in document order.'));
    key(one, 'Escape');
    await waitFor(() => expect(heard.at(-1)).toBe('Moving page 1 was cancelled. Nothing moved.'));
    expect(heard.join(' ')).not.toMatch(/page-1|before-page|draggable/);
  });

  it('says what a drop does, and counts the selection that moves with the page', async () => {
    render(<IntlProvider locale="en">{editor}</IntlProvider>);
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select page 1' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select page 2' }));
    const one = thumb(1);
    const heard = listen();
    one.focus();
    key(one, 'Space');
    await waitFor(() =>
      expect(heard).toContain(
        'Page 1 is over section 1. Dropping it here puts it in that section in document order. 1 other selected page moves with it.',
      ),
    );
    key(one, 'Space');
    await waitFor(() => expect(heard.at(-1)).toBe('Dropped page 1 in section 1, in document order. 1 other selected page moved with it.'));
  });
});

describe('the page board drag text under fr-CA', () => {
  it('comes from the catalog', async () => {
    renderWithIntl(editor, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() });
    const one = await screen.findByRole('button', { name: /^⟦Page ⟧1⟦, drag/ });
    await waitFor(() => expect(instructionsOf(one)).toMatch(/^⟦To pick up a page/));
    expect(one.getAttribute('aria-roledescription')).toBe('⟦draggable page⟧');
    // Every thumbnail handle: its name and its role description come from the catalog.
    for (const handle of screen.getAllByRole('button', { name: /^⟦Page ⟧\d⟦, drag/ }))
      expect(textOutsideCatalog(handle, { attributes: ['aria-label', 'aria-roledescription'] })).toEqual([]);
    const heard = listen();
    one.focus();
    key(one, 'Space');
    await waitFor(() =>
      expect(heard.at(-1)).toMatch(/^⟦Page ⟧1⟦ is over section ⟧1⟦\. Dropping it here puts it in that section in document order\. ?⟧/),
    );
    key(one, 'Escape');
    await waitFor(() => expect(heard.at(-1)).toBe('⟦Moving page ⟧1⟦ was cancelled. Nothing moved.⟧'));
  });
});
