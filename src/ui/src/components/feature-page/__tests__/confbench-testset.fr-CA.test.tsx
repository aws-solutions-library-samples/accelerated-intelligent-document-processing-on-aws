// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The ConfBench test set extension's page (feature-platform/confbench-testset) in French
 * (Canada): its text comes from its catalog, the tiers and notes its feature API sends are
 * worded by id when the English is the one the page knows and shown as sent otherwise, its
 * counts follow the language, and a language switch rewords an error on screen without a
 * remount (issue #2267).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import App from '@feature-platform/confbench-testset/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';
import { textOutsideCatalog } from '../../../test-utils/markedCatalog';

// With `marks.on`, the page's formatter marks everything it words, so a test can list the text
// the page shows that its catalog did not supply.
const marks = vi.hoisted(() => ({ on: false }));
vi.mock('@feature-platform/confbench-testset/feature-ui/src/i18n.generated', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@feature-platform/confbench-testset/feature-ui/src/i18n.generated')>();
  const { markText } = await import('../../../test-utils/bundledExtension');
  return {
    ...actual,
    createText: (locale: string | undefined) => (marks.on ? markText(actual.createText(locale)) : actual.createText(locale)),
  };
});

type Values = Record<string, string | number>;
const fr = (id: string, values?: Values) => catalogText('fr-CA', `extensions.confbenchTestset.${id}`, values);
const english = (id: string, values?: Values) => catalogText('en', `extensions.confbenchTestset.${id}`, values);

const CATALOG = {
  source: 'huggingface:amazon/ConfBench',
  totalFiles: 1346,
  totalBytes: 32_710_000_000,
  variants: [
    { name: 'original', files: 75, bytes: 300_000_000, note: 'Clean source document — no augmentation' },
    { name: 'custom99', files: 75, bytes: 1_000_000_000, note: 'Custom noise configuration' },
  ],
  tiers: [
    {
      id: 'clean',
      label: 'Clean baseline',
      summary: 'The 75 source invoices with no degradation. Equivalent to RealKIE-FCC-Verified; useful as the control arm.',
      testSetId: 'confbench-clean',
      variants: ['original'],
      files: 75,
      bytes: 300_000_000,
    },
    {
      id: 'later',
      label: 'A tier a newer backend adds',
      summary: 'Its summary, as the backend sends it.',
      testSetId: 'confbench-later',
      variants: ['original', 'custom99'],
      files: 150,
      bytes: 1_300_000_000,
    },
  ],
  deployed: {},
};
const JOBS = [
  {
    jobId: 'j1',
    testSetId: 'confbench-clean',
    tier: 'clean',
    jobStatus: 'RUNNING',
    plannedFiles: 525,
    filesUploaded: 100,
    filesSkipped: 20,
    filesFailed: 0,
    createdAt: '2026-12-29T03:00:00Z',
  },
  {
    jobId: 'j2',
    testSetId: 'confbench',
    tier: 'full',
    jobStatus: 'COMPLETED',
    plannedFiles: 1346,
    filesUploaded: 1346,
    filesInBucket: 1346,
    createdAt: '2026-12-28T03:00:00Z',
  },
];

interface Call {
  method: string;
  path: string;
  body?: unknown;
}
interface Backend {
  catalog?: typeof CATALOG;
  jobs?: object[];
  /** The answer to POST /ingest. */
  ingest?: () => Response;
  /** The answer to DELETE /dataset/<id>. */
  remove?: (testSetId: string) => Response;
  /** The answer to GET /variants. */
  variants?: () => Response;
}
const reply = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

/** The feature API, routed by method and path; returns the calls it got. */
function serve({ catalog = CATALOG, jobs = JOBS, ingest, remove, variants }: Backend = {}) {
  const calls: Call[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      const path = String(url).replace('https://api.example.test', '');
      calls.push({ method, path, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (method === 'POST' && path === '/ingest')
        return ingest ? ingest() : reply({ jobId: 'new', testSetId: 'confbench-clean', plannedFiles: 75 });
      if (method === 'DELETE' && path.startsWith('/dataset/')) {
        const testSetId = decodeURIComponent(path.slice('/dataset/'.length));
        return remove ? remove(testSetId) : reply({ testSetId, objectsDeleted: 10 });
      }
      if (path === '/variants') return variants ? variants() : reply(catalog);
      return reply({ jobs });
    }),
  );
  return calls;
}

const context = (locale: string) =>
  extensionContext({ featureId: 'confbench-testset', featureApiEndpoint: 'https://api.example.test', locale: locale as 'fr-CA' });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  marks.on = false;
});

describe('the ConfBench test set extension page in French (Canada)', () => {
  it('shows its headings, tiers, jobs and statuses from the catalog, the tagged sentences with no key warning', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    serve();
    render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(screen.getByText(fr('page.chooseSize'))).toBeTruthy());
    expect(screen.getByText(fr('tiers.cleanSummary'), { exact: false })).toBeTruthy();
    expect(screen.getByText(fr('tiers.customLabel'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.header'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.status.running'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.status.completed'))).toBeTruthy();
    expect(screen.getByText(fr('jobs.docsInBucket', { count: 1346 }))).toBeTruthy();
    expect(screen.getByText(fr('jobs.skipped', { count: 20 }))).toBeTruthy();
    expect(screen.getByText(fr('run.header'))).toBeTruthy();
    expect(screen.getAllByRole('button', { name: fr('jobs.deleteTestSet') }).length).toBe(2);
    expect(errors).not.toHaveBeenCalled();
  });

  it('shows a tier the page does not know as the backend sent it', async () => {
    serve();
    render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(screen.getByText('Its summary, as the backend sends it.', { exact: false })).toBeTruthy());
    expect(screen.getByText(/A tier a newer backend adds/)).toBeTruthy();
  });

  it('writes the counts of 1,000 or more with the English thousands separator', async () => {
    serve();
    render(<App {...context('en')} />);
    await waitFor(() => expect(screen.getByText(english('jobs.docsInBucket', { count: 1346 }))).toBeTruthy());
    expect(screen.getByText(/1,346 documents, /)).toBeTruthy();
  });

  it('rewords an error on screen when the language switches, without a remount', () => {
    const { rerender } = render(<App {...extensionContext({ locale: 'fr-CA' })} />);
    expect(screen.getByText(fr('page.noEndpoint'))).toBeTruthy();
    rerender(<App {...extensionContext({ locale: 'en' })} />);
    expect(screen.getByText(english('page.noEndpoint'))).toBeTruthy();
    expect(screen.queryByText(fr('page.noEndpoint'))).toBeNull();
  });
});

// ---------------------------------------------------------------------------------------------
// Dialogs, sections, notices and plurals (review findings F25, F26)
// ---------------------------------------------------------------------------------------------

type Locale = 'en' | 'fr-CA';
const textOf = (element: Element | null | undefined) => (element?.textContent ?? '').replace(/\s+/g, ' ').trim();
const wrap = () => createWrapper(document.body);
/** A button's text with the marks of a marked render taken off. */
const label = (button: { getElement(): HTMLElement }) => textOf(button.getElement()).replace(/[⟦⟧]/g, '');
const num = (locale: Locale, value: number, digits: number) =>
  new Intl.NumberFormat(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
const gb = (locale: Locale, value: number) => catalogText(locale, 'extensions.confbenchTestset.units.gb', { size: num(locale, value, 2) });
const mb = (locale: Locale, value: number) => catalogText(locale, 'extensions.confbenchTestset.units.mb', { size: num(locale, value, 1) });
const texts = { 'fr-CA': fr, en: english } as const;
const LOCALES: Locale[] = ['fr-CA', 'en'];
const COUNTS = [0, 1, 2];

const loaded = () => waitFor(() => expect(wrap().findTiles()).toBeTruthy());
const pickTile = (value: string) => act(() => wrap().findTiles()!.findInputByValue(value)!.click());
const clickIn = (root: { findAllButtons(): { getElement(): HTMLElement }[] }, name: string) => {
  const button = root.findAllButtons().find((b) => label(b) === name);
  if (!button) throw new Error(`no button ${name}`);
  act(() => button.getElement().click());
};
// Both dialogs stay in the page while closed: the open one is the visible one.
const modal = () =>
  wrap()
    .findAllModals()
    .find((m) => m.isVisible()) ?? wrap().findAllModals()[0];
const modalClosed = () =>
  waitFor(() =>
    expect(
      wrap()
        .findAllModals()
        .some((m) => m.isVisible()),
    ).toBe(false),
  );
const jobRow = (index: number) => wrap().findTable()!.findRows()[index];
const rowButton = (index: number) => createWrapper(jobRow(index).getElement()).findButton()!;

async function openDeployDialog(tier = 'later') {
  await loaded();
  pickTile(tier);
  clickIn(wrap(), fr('summary.deploy'));
  await waitFor(() => expect(modal().isVisible()).toBe(true));
}

describe('the Deploy test set dialog', () => {
  it('shows its header, the figures of the chosen tier, the warning with its sizes, and Cancel and Start ingest, in both languages', async () => {
    serve();
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await openDeployDialog();
    const content = () => textOf(modal().findContent().getElement());
    const check = (locale: Locale) => {
      const t = texts[locale];
      expect(textOf(modal().findHeader().getElement())).toBe(t('deployDialog.header'));
      for (const key of [
        'summary.testSet',
        'deployDialog.noiseVariants',
        'summary.documents',
        'summary.downloadSize',
        'summary.estStorage',
      ]) {
        expect(content()).toContain(t(key));
      }
      // The tier "later" has two variants and 150 files of 1.3 GB, deployed to confbench-later.
      expect(content()).toContain('confbench-later');
      expect(content()).toContain(gb(locale, 1.3));
      expect(content()).toContain(t('deployDialog.warning', { size: gb(locale, 1.3), fullSize: gb(locale, 32.71) }));
      const names = modal()
        .findFooter()!
        .findAllButtons()
        .map((b) => label(b));
      expect(names).toEqual([t('deployDialog.cancel'), t('deployDialog.startIngest')]);
    };
    check('fr-CA');
    expect(content()).toContain(`${fr('deployDialog.noiseVariants')}${num('fr-CA', 2, 0)}`);
    rerender(<App {...page} locale="en" />);
    check('en');
    expect(content()).not.toContain(fr('deployDialog.warning', { size: gb('fr-CA', 1.3), fullSize: gb('fr-CA', 32.71) }));
  });

  it('closes with Cancel and starts the chosen tier with Start ingest', async () => {
    const calls = serve();
    render(<App {...context('fr-CA')} />);
    await openDeployDialog();
    clickIn(modal().findFooter()!, fr('deployDialog.cancel'));
    await modalClosed();
    expect(calls.some((c) => c.method === 'POST')).toBe(false);
    clickIn(wrap(), fr('summary.deploy'));
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    clickIn(modal().findFooter()!, fr('deployDialog.startIngest'));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === 'POST')).toEqual([{ method: 'POST', path: '/ingest', body: { tier: 'later' } }]),
    );
  });

  it('shows no text of its own outside its catalog', async () => {
    marks.on = true;
    serve();
    render(<App {...context('fr-CA')} />);
    await loaded();
    pickTile('later');
    clickIn(wrap(), fr('summary.deploy'));
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    // confbench-later: the test set id the fake backend sends.
    expect(textOutsideCatalog(modal().getElement(), { allowed: ['confbench-later'] })).toEqual([]);
  });
});

describe('the Delete test set dialog', () => {
  it('opens from a completed or failed job, with its rich body whole, in both languages; a running job cannot open it', async () => {
    const calls = serve({
      jobs: [
        ...JOBS,
        {
          jobId: 'j3',
          testSetId: 'confbench-light',
          tier: 'light',
          jobStatus: 'FAILED',
          plannedFiles: 10,
          filesUploaded: 3,
          createdAt: '2026-12-27T03:00:00Z',
        },
      ],
    });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(wrap().findTable()!.findRows().length).toBe(3));
    // A running job's button is disabled.
    expect(rowButton(0).isDisabled()).toBe(true);
    expect(rowButton(1).isDisabled()).toBe(false);
    expect(rowButton(2).isDisabled()).toBe(false);
    act(() => rowButton(0).click());
    expect(
      wrap()
        .findAllModals()
        .some((m) => m.isVisible()),
    ).toBe(false);

    for (const [index, testSetId] of [
      [1, 'confbench'],
      [2, 'confbench-light'],
    ] as const) {
      act(() => rowButton(index).click());
      await waitFor(() => expect(modal().isVisible()).toBe(true));
      const check = (locale: Locale) => {
        const t = texts[locale];
        expect(textOf(modal().findHeader().getElement())).toBe(t('jobs.deleteTestSet'));
        const content = textOf(modal().findContent().getElement());
        expect(content).toContain(t('deleteDialog.body', { testSetId }));
        expect(content).toContain(t('deleteDialog.warning'));
        // The id sits in its own code element.
        expect(textOf(modal().findContent().getElement().querySelector('code'))).toBe(testSetId);
        const buttons = modal()
          .findFooter()!
          .findAllButtons()
          .map((b) => label(b));
        expect(buttons).toEqual([t('deployDialog.cancel'), t('deleteDialog.delete')]);
      };
      check('fr-CA');
      rerender(<App {...page} locale="en" />);
      check('en');
      expect(textOf(modal().findContent().getElement())).not.toContain(fr('deleteDialog.warning'));
      rerender(<App {...page} />);
      clickIn(modal().findFooter()!, fr('deployDialog.cancel'));
      await modalClosed();
    }
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
  });

  it('deletes the test set of the job with Delete', async () => {
    const calls = serve();
    render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(wrap().findTable()!.findRows().length).toBe(2));
    act(() => rowButton(1).click());
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    clickIn(modal().findFooter()!, fr('deleteDialog.delete'));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === 'DELETE')).toEqual([{ method: 'DELETE', path: '/dataset/confbench', body: undefined }]),
    );
  });

  it('shows no text of its own outside its catalog', async () => {
    marks.on = true;
    serve();
    render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(wrap().findTable()!.findRows().length).toBe(2));
    act(() => rowButton(1).click());
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    // confbench: the test set id of the fake job.
    expect(textOutsideCatalog(modal().getElement(), { allowed: ['confbench'] })).toEqual([]);
  });
});

describe('the Choose variants section', () => {
  const variantRow = (locale: Locale, name: string, bytes: number, files: number, note: string) =>
    texts[locale]('variants.row', { name, size: bytes >= 1e9 ? gb(locale, bytes / 1e9) : mb(locale, bytes / 1e6), files, note });

  it('shows its header counts, rows with bold name and hint, Select all and Clear, in both languages', async () => {
    serve();
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await loaded();
    expect(wrap().findExpandableSection()).toBeNull();
    pickTile('custom');
    const section = () => wrap().findExpandableSection()!;
    const check = (locale: Locale, selected: number) => {
      const t = texts[locale];
      expect(textOf(section().findHeader().getElement())).toContain(t('variants.header', { selected, total: 2 }));
      expect(textOf(section().findHeader().getElement())).toContain(t('variants.headerDescription'));
      const rows = section()
        .findContent()
        .findAllCheckboxes()
        .map((c) => c.findLabel().getElement());
      expect(rows.map(textOf)).toEqual([
        variantRow(locale, 'original', 300_000_000, 75, t('variants.note.original')),
        variantRow(locale, 'custom99', 1_000_000_000, 75, t('variants.note.customDefault')),
      ]);
      // The name is bold, the note is the hint in parentheses.
      expect(rows.map((r) => textOf(r.querySelector('strong')))).toEqual(['original', 'custom99']);
      expect(textOf(rows[0]).endsWith(`(${t('variants.note.original')})`)).toBe(true);
      const buttons = section()
        .findContent()
        .findAllButtons()
        .map((b) => label(b));
      expect(buttons).toEqual([t('variants.selectAll'), t('variants.clear')]);
    };
    check('fr-CA', 0);
    clickIn(section().findContent(), fr('variants.selectAll'));
    check('fr-CA', 2);
    // The chosen variants stay chosen when the language switches.
    rerender(<App {...page} locale="en" />);
    check('en', 2);
    expect(
      section()
        .findContent()
        .findAllCheckboxes()
        .every((c) => c.findNativeInput().getElement().checked),
    ).toBe(true);
    clickIn(section().findContent(), english('variants.clear'));
    check('en', 0);
    act(() => section().findContent().findAllCheckboxes()[0].findNativeInput().click());
    check('en', 1);
  });

  it('words variants.row for 0, 1 and 2 files in each language', async () => {
    const note = 'A note the backend sends';
    serve({
      catalog: {
        ...CATALOG,
        variants: [
          { name: 'zero', files: 0, bytes: 300_000_000, note },
          { name: 'one', files: 1, bytes: 300_000_000, note },
          { name: 'two', files: 2, bytes: 300_000_000, note },
        ],
      },
    });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await loaded();
    pickTile('custom');
    for (const locale of LOCALES) {
      if (locale === 'en') rerender(<App {...page} locale="en" />);
      const rows = wrap()
        .findExpandableSection()!
        .findContent()
        .findAllCheckboxes()
        .map((c) => textOf(c.findLabel().getElement()));
      expect(rows).toEqual(COUNTS.map((files, i) => variantRow(locale, ['zero', 'one', 'two'][i], 300_000_000, files, note)));
    }
  });

  it('shows no text of its own outside its catalog', async () => {
    marks.on = true;
    serve();
    const { container } = render(<App {...context('fr-CA')} />);
    await loaded();
    pickTile('custom');
    clickIn(wrap().findExpandableSection()!.findContent(), fr('variants.selectAll'));
    // Fixture data: test set and variant ids, the dash of an empty cell.
    const allowed = [
      'confbench-later',
      'confbench-clean',
      'confbench',
      'original',
      'custom99',
      'A tier a newer backend adds',
      'Its summary, as the backend sends it.',
      'Clean baseline',
      '—',
    ];
    expect(textOutsideCatalog(container, { allowed })).toEqual([]);
  });
});

describe('the notices, the deployed box and the empty list', () => {
  const startIngest = async (tierValue: string) => {
    await loaded();
    pickTile(tierValue);
    clickIn(wrap(), fr('summary.deploy'));
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    clickIn(modal().findFooter()!, fr('deployDialog.startIngest'));
  };
  const deleteJob = async () => {
    await waitFor(() => expect(wrap().findTable()!.findRows().length).toBe(2));
    act(() => rowButton(1).click());
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    clickIn(modal().findFooter()!, fr('deleteDialog.delete'));
  };

  it.each(COUNTS)('words the started notice for %i documents in each language, and rewords it on a switch', async (count) => {
    serve({ ingest: () => reply({ jobId: 'new', testSetId: 'confbench-clean', plannedFiles: count }) });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await startIngest('clean');
    const started = (locale: Locale) => texts[locale]('page.noticeStarted', { count, testSetId: 'confbench-clean' });
    await waitFor(() => expect(screen.getByText(started('fr-CA'))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(started('en'))).toBeTruthy();
    if (started('en') !== started('fr-CA')) expect(screen.queryByText(started('fr-CA'))).toBeNull();
  });

  it.each(COUNTS)('words the deleted notice for %i objects in each language, and rewords it on a switch', async (count) => {
    serve({ remove: (testSetId) => reply({ testSetId, objectsDeleted: count }) });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await deleteJob();
    const deleted = (locale: Locale) => texts[locale]('page.noticeDeleted', { count, testSetId: 'confbench' });
    await waitFor(() => expect(screen.getByText(deleted('fr-CA'))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(deleted('en'))).toBeTruthy();
    if (deleted('en') !== deleted('fr-CA')) expect(screen.queryByText(deleted('fr-CA'))).toBeNull();
  });

  it('rewords an error thrown by a call (request failed, no error text) when the language switches', async () => {
    serve({ ingest: () => new Response('', { status: 502 }) });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await startIngest('clean');
    await waitFor(() => expect(screen.getByText(fr('page.requestFailed', { status: 502 }))).toBeTruthy());
    expect(screen.getByText(fr('page.errorHeader'))).toBeTruthy();
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('page.requestFailed', { status: 502 }))).toBeTruthy();
    expect(screen.getByText(english('page.errorHeader'))).toBeTruthy();
    expect(screen.queryByText(fr('page.requestFailed', { status: 502 }))).toBeNull();
  });

  it('shows page.requestFailed when the catalog cannot be loaded and the server sent no text', async () => {
    serve({ variants: () => new Response('', { status: 503 }) });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText(fr('page.requestFailed', { status: 503 }))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('page.requestFailed', { status: 503 }))).toBeTruthy();
  });

  it('shows an error text the server sent as sent', async () => {
    serve({ ingest: () => new Response(JSON.stringify({ error: 'Quota reached' }), { status: 429 }) });
    render(<App {...context('fr-CA')} />);
    await startIngest('clean');
    await waitFor(() => expect(screen.getByText('Quota reached')).toBeTruthy());
  });

  it.each([1, 2])('shows the already-deployed box for %i objects, worded in each language', async (count) => {
    serve({ catalog: { ...CATALOG, deployed: { 'confbench-later': count } as Record<string, number> } });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await loaded();
    // The clean tier is not deployed: no box.
    pickTile('clean');
    expect(screen.queryByText(fr('summary.alreadyHeader', { testSetId: 'confbench-clean' }))).toBeNull();
    pickTile('later');
    for (const locale of LOCALES) {
      if (locale === 'en') rerender(<App {...page} locale="en" />);
      const t = texts[locale];
      expect(screen.getByText(t('summary.alreadyHeader', { testSetId: 'confbench-later' }))).toBeTruthy();
      expect(screen.getByText(t('summary.alreadyBody', { count }))).toBeTruthy();
    }
  });

  it('shows no already-deployed box when the test set holds 0 objects', async () => {
    serve({ catalog: { ...CATALOG, deployed: { 'confbench-later': 0 } as Record<string, number> } });
    render(<App {...context('fr-CA')} />);
    await loaded();
    pickTile('later');
    expect(screen.queryByText(fr('summary.alreadyHeader', { testSetId: 'confbench-later' }))).toBeNull();
  });

  it('shows the empty job list with its bold action, in both languages', async () => {
    serve({ jobs: [] });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await loaded();
    const empty = () => wrap().findTable()!.findEmptyRegion()!.getElement();
    expect(textOf(empty())).toBe(fr('jobs.empty'));
    expect(textOf(empty().querySelector('b'))).toBe(fr('summary.deploy'));
    rerender(<App {...page} locale="en" />);
    expect(textOf(empty())).toBe(english('jobs.empty'));
    expect(textOf(empty().querySelector('b'))).toBe(english('summary.deploy'));
  });

  it('shows no text of its own outside its catalog: the empty list, an already-deployed box and a notice', async () => {
    marks.on = true;
    serve({ jobs: [], catalog: { ...CATALOG, deployed: { 'confbench-later': 3 } as Record<string, number> } });
    const { container } = render(<App {...context('fr-CA')} />);
    await loaded();
    pickTile('later');
    clickIn(wrap(), fr('summary.deploy'));
    await waitFor(() => expect(modal().isVisible()).toBe(true));
    clickIn(modal().findFooter()!, fr('deployDialog.startIngest'));
    await waitFor(() => expect(document.querySelector('[data-analytics-alert="success"]')).toBeTruthy());
    // Fixture data: test set ids, tier labels and summaries the fake backend sends, and the dash of an empty cell.
    const allowed = [
      'confbench-later',
      'confbench-clean',
      'Clean baseline',
      'A tier a newer backend adds',
      'Its summary, as the backend sends it.',
      '—',
    ];
    expect(textOutsideCatalog(container, { allowed })).toEqual([]);
  });

  it('shows no text of its own outside its catalog: an error', async () => {
    marks.on = true;
    serve({ variants: () => new Response('', { status: 503 }) });
    const { container } = render(<App {...context('fr-CA')} />);
    await waitFor(() => expect(container.textContent).toContain('503'));
    expect(textOutsideCatalog(container)).toEqual([]);
  });
});

describe('the plural messages of the page', () => {
  const tier = (id: string, files: number, variants: string[]) => ({
    id,
    label: `Label ${id}`,
    summary: `Summary ${id}`,
    testSetId: `confbench-${id}`,
    variants,
    files,
    bytes: 300_000_000,
  });

  it('words page.description for 0, 1 and 2 documents in each language', async () => {
    for (const files of COUNTS) {
      serve({ catalog: { ...CATALOG, totalFiles: files } });
      const page = context('fr-CA');
      const { rerender, unmount } = render(<App {...page} />);
      await loaded();
      for (const locale of LOCALES) {
        if (locale === 'en') rerender(<App {...page} locale="en" />);
        const description = wrap().findAllHeaders()[0].findDescription()!.getElement();
        expect(textOf(description)).toBe(texts[locale]('page.description', { count: files, size: gb(locale, 32.71) }));
      }
      unmount();
    }
  });

  it('words tiers.tileDescription for 0, 1 and 2 documents and variants in each language', async () => {
    const catalog = { ...CATALOG, tiers: [tier('a', 0, []), tier('b', 1, ['original']), tier('c', 2, ['original', 'custom99'])] };
    serve({ catalog });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await loaded();
    for (const locale of LOCALES) {
      if (locale === 'en') rerender(<App {...page} locale="en" />);
      const descriptions = wrap()
        .findTiles()!
        .findItems()
        .slice(0, 3)
        .map((item) => textOf(item.findDescription()?.getElement()));
      expect(descriptions).toEqual(
        COUNTS.map((n) => texts[locale]('tiers.tileDescription', { files: n, variants: n, summary: `Summary ${['a', 'b', 'c'][n]}` })),
      );
    }
  });

  it('words the job table messages for 0, 1 and 2 in each language', async () => {
    const jobs = [
      ...COUNTS.map((n) => ({
        jobId: `done${n}`,
        testSetId: `done-${n}`,
        tier: 'custom',
        variants: ['v', 'w'].slice(0, n),
        jobStatus: 'COMPLETED',
        plannedFiles: 10,
        filesUploaded: 5,
        filesInBucket: n,
        filesSkipped: n,
        filesFailed: 2 - n,
      })),
      { jobId: 'run1', testSetId: 'run-1', tier: 'clean', jobStatus: 'RUNNING', plannedFiles: 1, filesUploaded: 0 },
      { jobId: 'run2', testSetId: 'run-2', tier: 'clean', jobStatus: 'RUNNING', plannedFiles: 2, filesUploaded: 1 },
      { jobId: 'run0', testSetId: 'run-0', tier: 'clean', jobStatus: 'RUNNING', plannedFiles: 0 },
    ];
    serve({ jobs });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(wrap().findTable()!.findRows().length).toBe(6));
    for (const locale of LOCALES) {
      if (locale === 'en') rerender(<App {...page} locale="en" />);
      const t = texts[locale];
      const row = (i: number) => textOf(jobRow(i).getElement());
      COUNTS.forEach((n) => {
        expect(row(n)).toContain(t('jobs.customVariants', { count: n }));
        expect(row(n)).toContain(t('jobs.docsInBucket', { count: n }));
        if (n > 0) expect(row(n)).toContain(t('jobs.skipped', { count: n }));
        else expect(row(n)).not.toContain(t('jobs.skipped', { count: 0 }));
        if (n < 2) expect(row(n)).toContain(t('jobs.failed', { count: 2 - n }));
        else expect(row(n)).not.toContain(t('jobs.failed', { count: 0 }));
      });
      expect(row(3)).toContain(t('jobs.progressInfo', { done: 0, planned: 1 }));
      expect(row(4)).toContain(t('jobs.progressInfo', { done: 1, planned: 2 }));
      // A job with nothing planned shows a dash, not a progress bar.
      expect(row(5)).not.toContain(t('jobs.progressInfo', { done: 0, planned: 0 }));
    }
  });
});

describe('the job table', () => {
  it('names a tier the page knows as its tiles do, in each language, and any other as sent', async () => {
    const newer = { jobId: 'j3', testSetId: 'confbench-newer', tier: 'newer', jobStatus: 'COMPLETED', plannedFiles: 1, filesUploaded: 1 };
    serve({ jobs: [...JOBS, newer] });
    const page = context('fr-CA');
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(wrap().findTable()!.findRows().length).toBe(3));
    // The small line under the test set id in its cell: the job's tier.
    const tierLine = (row: number) =>
      textOf(
        wrap()
          .findTable()!
          .findBodyCell(row + 1, 1)!
          .getElement()
          .querySelector('small'),
      );
    for (const locale of LOCALES) {
      if (locale === 'en') rerender(<App {...page} locale="en" />);
      expect(tierLine(0)).toBe(texts[locale]('tiers.cleanLabel'));
      expect(tierLine(1)).toBe(texts[locale]('tiers.fullLabel'));
      expect(tierLine(2)).toBe('newer');
    }
  });
});
