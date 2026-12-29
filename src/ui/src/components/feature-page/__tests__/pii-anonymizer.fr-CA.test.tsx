// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The PII Anonymization extension's page (feature-platform/pii-anonymizer) in French (Canada):
 * its warning, tabs, Config Pairing form and Redaction Report show their text from the catalog,
 * the mode names as the glossary keeps them, and the bold parts inside their sentences with no
 * key warning; the report's counts take the plural forms of the text's own language, and the
 * English thousands separator from 1,000; a language switch rewords the chosen options and an
 * error on screen without a remount (issue #2267).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import App from '@feature-platform/pii-anonymizer/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';

type Values = Record<string, string | number>;
const fr = (id: string, values?: Values) => catalogText('fr-CA', `extensions.piiAnonymizer.${id}`, values);
const english = (id: string, values?: Values) => catalogText('en', `extensions.piiAnonymizer.${id}`, values);
const textOf = (element: Element | null | undefined) => element?.textContent?.replace(/\s+/g, ' ').trim();

const row = (documentId: string, overrides: Record<string, unknown> = {}) => ({
  documentId,
  createdAt: '2026-12-29T03:00:00Z',
  mode: 'redactcopy_and_stop',
  piiCount: 3,
  mappingStored: true,
  attributesCarried: 'inline',
  companionConfigVersion: 'my-base__pii_target',
  ...overrides,
});

const ROWS = [
  row('claim-a.pdf'),
  row('claim-b.pdf', { mode: 'redactcopy_and_continue', piiCount: 5, mappingStored: false, attributesCarried: 'dropped' }),
  row('other.pdf', { piiCount: 4 }),
];

/** The feature API: its configuration, the report and one document's mapping. */
function serve(rows: unknown[] = ROWS, totalPiiRedacted = 12) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const path = String(url).replace('https://api.example.test', '');
      if (path === '/config') {
        return new Response(
          JSON.stringify({ feature: 'pii-anonymizer', hookFunctionArn: null, region: 'us-east-1', tokenizerFunctionArn: null }),
          { status: 200 },
        );
      }
      if (path.endsWith('/mapping')) {
        const mapping = { 'Original value': 'Replacement value' };
        return new Response(JSON.stringify({ documentId: 'claim-a.pdf', mapping }), { status: 200 });
      }
      return new Response(JSON.stringify({ rows, total: rows.length, totalPiiRedacted, window: '2h', asOf: '2026-12-29T03:00:00Z' }), {
        status: 200,
      });
    }),
  );
}

const VERSIONS = {
  data: { getConfigVersions: { success: true, versions: [{ versionName: 'my-base', isActive: true }, { versionName: 'other' }] } },
};

/** What the host's GraphQL-shaped client answers: each test sets it. */
let hostAnswer: (query: string) => unknown = () => VERSIONS;

beforeEach(() => {
  hostAnswer = () => VERSIONS;
  // The page keeps the first client it is given, so the stub answers through `hostAnswer`.
  (window as unknown as { IdpFeatureHost?: unknown }).IdpFeatureHost = {
    generateClient: () => ({ graphql: async ({ query }: { query: string }) => hostAnswer(query) }),
  };
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (window as unknown as { IdpFeatureHost?: unknown }).IdpFeatureHost;
});

const context = (overrides: Parameters<typeof extensionContext>[0] = {}) =>
  extensionContext({
    featureId: 'pii-anonymizer',
    installedVersion: '0.3.14',
    featureApiEndpoint: 'https://api.example.test',
    ...overrides,
  });

const triggers = () =>
  createWrapper(document.body)
    .findAllSelects()
    .map((s) => textOf(s.findTrigger().getElement()));

describe('the PII Anonymization extension page in French (Canada)', () => {
  it('shows its title, warning, tabs and form from the catalog, the bold text inside its sentence, with no key warning', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    serve();
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(screen.getByText(fr('pairing.baseLabel'))).toBeTruthy());
    expect(screen.getByText(fr('app.name'))).toBeTruthy();
    expect(screen.getByText(fr('app.description', { version: '0.3.14' }))).toBeTruthy();
    expect(screen.getByText(fr('app.experimentalHeader'))).toBeTruthy();
    const bold = container.querySelector('b');
    expect(textOf(bold?.parentElement)).toBe(fr('app.experimentalBody'));
    expect(screen.getByRole('tab', { name: fr('app.tabPairing') })).toBeTruthy();
    expect(screen.getByRole('tab', { name: fr('app.tabReport') })).toBeTruthy();
    for (const label of [
      'pairing.description',
      'pairing.baseDescription',
      'pairing.modeLabel',
      'pairing.detectionModelLabel',
      'pairing.redactionLabel',
      'pairing.storeMappingLabel',
      'pairing.storeMappingCheckbox',
    ]) {
      expect(screen.getByText(fr(label))).toBeTruthy();
    }
    expect(screen.getByRole('button', { name: fr('pairing.saveConfigPair') })).toBeTruthy();
    // The mode names stay English: the glossary and the extension's guide name them so.
    expect(fr('mode.stopLabel')).toBe(english('mode.stopLabel'));
    expect(triggers()).toEqual([fr('pairing.basePlaceholder'), fr('mode.stopLabel'), fr('model.haiku'), fr('redaction.synthetic')]);
    expect(errors).not.toHaveBeenCalled();
  });

  it('rewords the chosen profile and options when the language switches, without a remount', async () => {
    serve();
    // Only the language changes, as when the host re-renders the page on a switch.
    const page = context();
    const { container, rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText(fr('pairing.baseLabel'))).toBeTruthy());
    const [base, , , redaction] = createWrapper(document.body).findAllSelects();
    act(() => base.openDropdown());
    act(() => base.selectOptionByValue('my-base'));
    act(() => redaction.openDropdown());
    act(() => redaction.selectOptionByValue('blackout'));
    const active = { name: 'my-base' };
    expect(triggers()).toEqual([fr('pairing.baseActive', active), fr('mode.stopLabel'), fr('model.haiku'), fr('redaction.blackout')]);
    const names = { initiating: 'my-base__pii_stop', companion: 'my-base__pii_target' };
    const willCreate = () => [...container.querySelectorAll('b')].find((b) => b.textContent === names.initiating)?.parentElement;
    expect(textOf(willCreate())).toBe(fr('pairing.willCreatePair', names));
    rerender(<App {...page} locale="en" />);
    expect(triggers()).toEqual([
      english('pairing.baseActive', active),
      english('mode.stopLabel'),
      english('model.haiku'),
      english('redaction.blackout'),
    ]);
    expect(textOf(willCreate())).toBe(english('pairing.willCreatePair', names));
  });

  it('words an error from the host where it shows it, and rewords it on a switch', async () => {
    serve();
    hostAnswer = () => ({ data: { getConfigVersions: { success: false } } });
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText(fr('host.listFailed'))).toBeTruthy());
    expect(screen.getByText(fr('pairing.errorHeader'))).toBeTruthy();
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('host.listFailed'))).toBeTruthy();
    expect(screen.getByText(english('pairing.errorHeader'))).toBeTruthy();
    expect(screen.queryByText(fr('host.listFailed'))).toBeNull();
  });

  it('shows the Redaction Report in French, its match count with the plural forms of each language at 0, 1 and 2', async () => {
    serve();
    const page = context();
    const { rerender } = render(<App {...page} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: fr('app.tabReport') })));
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    // The tab and the report's heading share their words; the heading carries the row count too.
    expect(screen.getByRole('heading', { name: (name) => name.startsWith(fr('report.title')) })).toBeTruthy();
    expect(screen.getByText(fr('report.description', { count: 12 }))).toBeTruthy();
    for (const column of [
      'column.document',
      'column.mapping',
      'column.piiCount',
      'column.mode',
      'column.attributes',
      'column.when',
      'column.processedAs',
    ]) {
      expect(screen.getAllByText(fr(column)).length).toBeGreaterThan(0);
    }
    expect(screen.getAllByRole('button', { name: fr('cell.viewMapping') })).toHaveLength(2);
    expect(screen.getByText(fr('cell.notStored'))).toBeTruthy();
    expect(screen.getAllByText(fr('cell.carried'))).toHaveLength(2);
    expect(screen.getByText(fr('cell.dropped'))).toBeTruthy();
    expect(triggers()).toEqual([fr('window.twoHours')]);
    const filter = createWrapper(document.body).findTextFilter()!;
    const matches = (typed: string) => {
      act(() => filter.findInput().setInputValue(typed));
      return textOf(filter.findResultsCount().getElement());
    };
    // French takes the singular at 0 and 1.
    expect(matches('claim')).toBe('2 correspondances');
    expect(matches('claim-a')).toBe('1 correspondance');
    expect(matches('none')).toBe('0 correspondance');
    rerender(<App {...page} locale="en" />);
    expect(textOf(filter.findResultsCount().getElement())).toBe('0 matches');
    expect(matches('claim-a')).toBe('1 match');
    expect(matches('claim')).toBe('2 matches');
  });

  it('writes the counts of 1,000 or more with the English thousands separator', async () => {
    serve([row('claim-large.pdf', { piiCount: 1200 })], 1204);
    render(<App {...context({ locale: 'en' })} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: english('app.tabReport') })));
    await waitFor(() => expect(screen.getByText('1,200')).toBeTruthy());
    expect(screen.getByText(english('report.description', { count: '1,204' }))).toBeTruthy();
  });

  it('opens a document’s mapping with its dialog worded in French', async () => {
    serve();
    render(<App {...context()} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: fr('app.tabReport') })));
    const [view] = await screen.findAllByRole('button', { name: fr('cell.viewMapping') });
    act(() => fireEvent.click(view));
    await waitFor(() => expect(screen.getByText('Replacement value')).toBeTruthy());
    expect(screen.getByText(fr('mapping.title'))).toBeTruthy();
    expect(screen.getByText(fr('mapping.warning'))).toBeTruthy();
    expect(screen.getByText(fr('mapping.columnOriginal'))).toBeTruthy();
    expect(screen.getByText(fr('mapping.columnSynthetic'))).toBeTruthy();
    expect(screen.getByRole('button', { name: fr('mapping.close') })).toBeTruthy();
  });
});
