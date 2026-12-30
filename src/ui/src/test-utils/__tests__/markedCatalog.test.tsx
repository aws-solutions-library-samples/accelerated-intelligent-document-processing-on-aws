// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * `markedCatalog` marks every catalog text and keeps the ICU around it, and
 * `textOutsideCatalog` finds what a render shows outside the marks: a hardcoded string, an
 * English argument, a placeholder. Fixture data a test names in `allowed` is not reported.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import { defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';
import en from '../../i18n/en.json';
import { markedCatalog, markMessage, textOutsideCatalog } from '../markedCatalog';
import { renderWithIntl } from '../renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../i18nCatalogsMock'));

const messages = defineMessages<{
  files: { readonly count: number; readonly folder: string; readonly b: MessageTag };
  hello: NoMessageValues;
}>({
  files: {
    id: 'test.marked.files',
    defaultMessage: '{count, plural, one {# file} other {# files}} in <b>{folder}</b>',
    description: 'Test.',
  },
  hello: { id: 'test.marked.hello', defaultMessage: 'Hello', description: 'Test.' },
});

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <b>{chunks}</b>;

const Screen = ({ count, extra }: { count: number; extra?: string }): React.JSX.Element => {
  const intl = useIntl();
  return (
    <div data-testid="root">
      <p>{intl.formatMessage(messages.files, { count, folder: 'acme/', b: bold })}</p>
      <input placeholder={intl.formatMessage(messages.hello)} />
      {extra && <span>{extra}</span>}
    </div>
  );
};

const FIXTURE = {
  'test.marked.files': markMessage(messages.files.defaultMessage),
  'test.marked.hello': markMessage(messages.hello.defaultMessage),
};

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('markedCatalog', () => {
  it('marks each literal run and keeps the arguments, plurals and tags', async () => {
    renderWithIntl(<Screen count={2} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FIXTURE });
    expect(await screen.findByText(/⟦ files⟧/)).toBeInTheDocument();
    expect(screen.getByTestId('root').querySelector('p')?.textContent).toBe('2⟦ files⟧⟦ in ⟧acme/');
    expect(screen.getByTestId('root').querySelector('b')?.textContent).toBe('acme/');
    expect(screen.getByPlaceholderText('⟦Hello⟧')).toBeInTheDocument();
  });

  it('holds every message of en.json', () => {
    expect(Object.keys(markedCatalog())).toEqual(Object.keys(en));
  });
});

describe('textOutsideCatalog', () => {
  it('reports nothing when every text is marked or allowed', async () => {
    renderWithIntl(<Screen count={1} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FIXTURE });
    await screen.findByText(/⟦ file⟧/);
    expect(textOutsideCatalog(screen.getByTestId('root'), { allowed: ['acme/'] })).toEqual([]);
  });

  it('reports a hardcoded string, an unlisted value and an English placeholder', async () => {
    renderWithIntl(<Screen count={1} extra="Hardcoded" />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: {} });
    await screen.findByText('Hardcoded');
    expect(textOutsideCatalog(screen.getByTestId('root'))).toEqual(['1 file in ', 'acme/', 'Hardcoded', 'Hello']);
  });

  it('reads the attributes it is asked to read', async () => {
    renderWithIntl(<button aria-label="Close">x</button>, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FIXTURE });
    const button = await screen.findByRole('button');
    expect(textOutsideCatalog(button, { allowed: ['x'] })).toEqual([]);
    expect(textOutsideCatalog(button, { allowed: ['x'], attributes: ['aria-label'] })).toEqual(['Close']);
  });
});
