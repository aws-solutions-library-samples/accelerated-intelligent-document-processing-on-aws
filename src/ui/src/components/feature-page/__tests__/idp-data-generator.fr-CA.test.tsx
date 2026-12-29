// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Set Generator extension's page (feature-platform/idp-data-generator) in French
 * (Canada): every text comes from its catalog, the bold path sits inside its translated
 * sentence with no React key warning, and a language switch re-words the page without a
 * remount (issue #2267).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import App from '@feature-platform/idp-data-generator/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';

const fr = (id: string, values?: Record<string, string | number>) => catalogText('fr-CA', `extensions.idpDataGenerator.${id}`, values);
const english = (id: string, values?: Record<string, string | number>) => catalogText('en', `extensions.idpDataGenerator.${id}`, values);
const textOf = (element: Element | null) => element?.textContent?.replace(/\s+/g, ' ').trim();

afterEach(() => vi.restoreAllMocks());

describe('the Test Set Generator extension page in French (Canada)', () => {
  it('shows its text from the catalog, the bold path inside its sentence, with no key warning', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container } = render(<App {...extensionContext({ installedVersion: '0.1.21' })} />);
    expect(screen.getByText(fr('page.title'))).toBeTruthy();
    expect(screen.getByText(fr('page.description', { version: '0.1.21' }))).toBeTruthy();
    expect(screen.getByText(fr('page.intro'))).toBeTruthy();
    const strong = container.querySelector('strong');
    expect(textOf(strong?.parentElement ?? null)).toBe(fr('page.howTo'));
    expect(screen.getByText(fr('page.testStudioLink'))).toBeTruthy();
    expect(screen.getByText(fr('page.seedDocsLink'))).toBeTruthy();
    expect(container.querySelector(`[aria-label="${fr('page.opensInNewTab')}"]`)).toBeTruthy();
    expect(errors).not.toHaveBeenCalled();
  });

  it('re-words the page when the language switches, without a remount', () => {
    const { rerender } = render(<App {...extensionContext()} />);
    expect(screen.getByText(fr('page.title'))).toBeTruthy();
    rerender(<App {...extensionContext({ locale: 'en' })} />);
    expect(screen.getByText(english('page.title'))).toBeTruthy();
    expect(screen.getByText(english('page.testStudioLink'))).toBeTruthy();
  });
});
