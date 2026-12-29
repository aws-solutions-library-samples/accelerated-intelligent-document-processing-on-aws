// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The sample extension's page (feature-platform/sample-feature, docs-by-status) in French
 * (Canada): every text comes from its catalog, and a language switch re-words the page,
 * an error on screen included, without a remount (issue #2267).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

import App from '@feature-platform/sample-feature/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';

const fr = (id: string, values?: Record<string, string | number>) => catalogText('fr-CA', `extensions.docsByStatus.${id}`, values);
const english = (id: string, values?: Record<string, string | number>) => catalogText('en', `extensions.docsByStatus.${id}`, values);

function serveCounts(window: string) {
  vi.stubGlobal(
    'fetch',
    vi.fn(
      async () =>
        new Response(JSON.stringify({ counts: { COMPLETED: 3, FAILED: 1, QUEUED: 0 }, total: 4, window, asOf: '2026-12-29T03:00:00Z' }), {
          status: 200,
        }),
    ),
  );
}

afterEach(() => vi.unstubAllGlobals());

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
    // The period the API counted over, and the selected option, both « Depuis toujours ».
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
});
