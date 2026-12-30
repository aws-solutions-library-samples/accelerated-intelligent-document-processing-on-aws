// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Strands Decider extension's page (feature-platform/decision-model-decider) in French
 * (Canada): every text comes from its catalog, the profile name and the guide link sit inside
 * their translated sentences with no React key warning, and a language switch re-words the
 * page without a remount (issue #2267).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

import App from '@feature-platform/decision-model-decider/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';

const fr = (id: string) => catalogText('fr-CA', `extensions.decisionModelDecider.${id}`);
const english = (id: string) => catalogText('en', `extensions.decisionModelDecider.${id}`);
/** The line under the title, with the installed version. */
const description = (locale: 'en' | 'fr-CA', version: string) =>
  catalogText(locale, 'extensions.decisionModelDecider.page.description', { version });
const textOf = (element: Element | null) => element?.textContent?.replace(/\s+/g, ' ').trim();

afterEach(() => vi.restoreAllMocks());

describe('the Strands Decider extension page in French (Canada)', () => {
  it('shows its text from the catalog, the tagged sentences whole, with no key warning', () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const context = extensionContext({ featureId: 'decision-model-decider', installedVersion: '0.1.9', mainStackName: 'IDP-test' });
    const { container } = render(<App {...context} />);
    expect(screen.getByText(fr('page.title'))).toBeTruthy();
    expect(screen.getByText(description('fr-CA', '0.1.9'))).toBeTruthy();
    expect(screen.getByText(fr('page.intro'))).toBeTruthy();
    for (const label of ['page.configurationProfile', 'page.hostStack', 'page.endpoint', 'page.endpointValue']) {
      expect(screen.getByText(fr(label))).toBeTruthy();
    }
    const code = container.querySelector('code');
    expect(textOf(code)).toBe('decision-model-decider');
    const note = catalogText('fr-CA', 'extensions.decisionModelDecider.page.profileNote', {
      profile: 'decision-model-decider',
    });
    expect(textOf(code?.closest('p') ?? null)).toBe(note);
    const link = screen.getByRole('link');
    expect(link.getAttribute('href')).toContain('docs/extensions/decision-model-decider.md');
    expect(textOf(link.parentElement)).toBe(fr('page.guideLink'));
    expect(errors).not.toHaveBeenCalled();
  });

  it('re-words the page when the language switches, without a remount', () => {
    const { rerender } = render(<App {...extensionContext()} />);
    expect(screen.getByText(fr('page.title'))).toBeTruthy();
    expect(screen.getByText(description('fr-CA', '0.1.0'))).toBeTruthy();
    rerender(<App {...extensionContext({ locale: 'en' })} />);
    expect(screen.getByText(english('page.title'))).toBeTruthy();
    expect(screen.getByText(description('en', '0.1.0'))).toBeTruthy();
    expect(screen.getByText(english('page.intro'))).toBeTruthy();
  });
});
