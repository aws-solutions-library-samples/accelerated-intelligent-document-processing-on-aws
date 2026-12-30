// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The sample extension's page (feature-platform/sample-feature, docs-by-status) in French
 * (Canada): every text comes from its catalog, and a language switch re-words the page,
 * an error on screen included, without a remount (issue #2267).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import App from '@feature-platform/sample-feature/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';
import { textOutsideCatalog } from '../../../test-utils/markedCatalog';

// With `marks.on`, the page's formatter marks everything it words, so a test can list the text
// the page shows that its catalog did not supply.
const marks = vi.hoisted(() => ({ on: false }));
vi.mock('@feature-platform/sample-feature/feature-ui/src/i18n.generated', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@feature-platform/sample-feature/feature-ui/src/i18n.generated')>();
  const { markText } = await import('../../../test-utils/bundledExtension');
  return {
    ...actual,
    createText: (locale: string | undefined) => (marks.on ? markText(actual.createText(locale)) : actual.createText(locale)),
  };
});

const fr = (id: string, values?: Record<string, string | number>) => catalogText('fr-CA', `extensions.docsByStatus.${id}`, values);
const english = (id: string, values?: Record<string, string | number>) => catalogText('en', `extensions.docsByStatus.${id}`, values);

function serveCounts(window: string, counts: Record<string, number> = { COMPLETED: 3, FAILED: 1, QUEUED: 0 }) {
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(JSON.stringify({ counts, total, window, asOf: '2026-12-29T03:00:00Z' }), {
          status: 200,
        }),
    ),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  marks.on = false;
});

const periodTrigger = () => createWrapper(document.body).findSelect()!.findTrigger().getElement().textContent?.replace(/\s+/g, ' ').trim();

describe('the sample extension page in French (Canada)', () => {
  it('shows its title, period list, button and labels from the catalog', async () => {
    serveCounts('all');
    render(<App {...extensionContext({ featureApiEndpoint: 'https://api.example.test', installedVersion: '0.2.10' })} />);
    expect(screen.getByText(fr('page.title'))).toBeTruthy();
    expect(screen.getByText(fr('page.description', { version: '0.2.10' }))).toBeTruthy();
    expect(screen.getByRole('button', { name: fr('page.refresh') })).toBeTruthy();
    await waitFor(() => expect(screen.getByText(fr('summary.total'))).toBeTruthy());
    expect(screen.getByText(fr('summary.window'))).toBeTruthy();
    expect(screen.getByText(fr('summary.asOf'))).toBeTruthy();
    // The period the API counted over, and the selected option, both « Toute la période ».
    expect(screen.getAllByText(fr('window.allTime')).length).toBeGreaterThanOrEqual(2);
  });

  it('writes a period in hours in French', async () => {
    serveCounts('24h');
    render(<App {...extensionContext({ featureApiEndpoint: 'https://api.example.test' })} />);
    await waitFor(() => expect(screen.getByText(fr('window.hours', { count: '24' }))).toBeTruthy());
  });

  it('re-words an error on screen when the language switches, without a remount', () => {
    const { rerender } = render(<App {...extensionContext()} />);
    expect(screen.getByText(fr('page.noEndpoint'))).toBeTruthy();
    rerender(<App {...extensionContext({ locale: 'en' })} />);
    expect(screen.getByText(english('page.noEndpoint'))).toBeTruthy();
    expect(screen.queryByText(fr('page.noEndpoint'))).toBeNull();
    expect(screen.getByText(english('page.title'))).toBeTruthy();
  });

  it('rewords the chosen period when the language switches', async () => {
    serveCounts('7d');
    // Only the language changes, as when the host re-renders the page on a switch.
    const page = extensionContext({ featureApiEndpoint: 'https://api.example.test' });
    const { rerender } = render(<App {...page} />);
    const period = createWrapper(document.body).findSelect()!;
    act(() => period.openDropdown());
    act(() => period.selectOptionByValue('7d'));
    expect(periodTrigger()).toBe(fr('window.last7Days'));
    rerender(<App {...page} locale="en" />);
    expect(periodTrigger()).toBe(english('window.last7Days'));
  });

  it('groups the counts of 1,000 or more as each language writes them', async () => {
    serveCounts('all', { COMPLETED: 12000, FAILED: 345 });
    const page = extensionContext({ featureApiEndpoint: 'https://api.example.test' });
    const { rerender } = render(<App {...page} locale="en" />);
    await waitFor(() => expect(screen.getByText('12,345')).toBeTruthy());
    rerender(<App {...page} />);
    // French groups with a no-break space: « 12 345 ».
    await waitFor(() => expect(screen.getByText(fr('summary.total'))).toBeTruthy());
    // The page writes a no-break space; Testing Library compares a page's text with its spaces made plain.
    expect(new Intl.NumberFormat('fr-CA').format(12345)).toBe('12\u00a0345');
    expect(screen.getByText('12 345')).toBeTruthy();
  });

  it('shows no text of its own outside its catalog', async () => {
    marks.on = true;
    serveCounts('24h');
    const { container } = render(
      <App {...extensionContext({ featureApiEndpoint: 'https://api.example.test', installedVersion: '0.2.10' })} />,
    );
    await waitFor(() => expect(screen.getByText(/⟦Total⟧|⟦Total/)).toBeTruthy());
    expect(textOutsideCatalog(container)).toEqual([]);
  });
});
