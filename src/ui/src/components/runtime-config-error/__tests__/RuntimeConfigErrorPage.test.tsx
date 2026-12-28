// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { act, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { RuntimeConfigError, type RuntimeConfigProblem } from '../../../runtime-config';
import { RuntimeConfigErrorPage, problemOf, renderRuntimeConfigError } from '../RuntimeConfigErrorPage';

describe('RuntimeConfigErrorPage', () => {
  it.each<[RuntimeConfigProblem, RegExp]>([
    [{ kind: 'unreachable' }, /runtime-config\.json could not be fetched\.$/],
    [{ kind: 'unreachable', status: 403 }, /could not be fetched \(HTTP status 403\)/],
    [{ kind: 'notJson' }, /is not valid JSON/],
    [{ kind: 'notObject' }, /does not contain a JSON object/],
    [{ kind: 'schemaVersion', found: '2' }, /has schema version 2, but this version of the web UI reads only schema version 1/],
    [{ kind: 'missing', field: 'userPoolId' }, /has no value for userPoolId/],
    [{ kind: 'wrongType', field: 'shouldHideSignUp', expected: 'boolean' }, /shouldHideSignUp .* must be true or false/],
    [{ kind: 'wrongType', field: 'apiBaseUrl', expected: 'url' }, /apiBaseUrl .* must be an absolute http or https URL/],
    [{ kind: 'wrongType', field: 'region', expected: 'string' }, /region .* must be text/],
  ])('explains %j', (problem, reason) => {
    renderWithIntl(<RuntimeConfigErrorPage problem={problem} />);
    expect(screen.getByText('The web UI could not load its configuration')).toBeInTheDocument();
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });

  it('renders in French (Canada) from the shipped catalog', async () => {
    renderWithIntl(<RuntimeConfigErrorPage problem={{ kind: 'missing', field: 'userPoolId' }} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
    });
    await waitFor(() => expect(screen.queryByText('The web UI could not load its configuration')).not.toBeInTheDocument());
    expect(screen.getByText(/userPoolId/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Recharger' })).toBeInTheDocument();
    expect(screen.getByText(/ne fournit aucune valeur pour userPoolId/)).toBeInTheDocument();
  });
});

describe('problemOf', () => {
  it('keeps the problem of a RuntimeConfigError and reads anything else as unreachable', () => {
    expect(problemOf(new RuntimeConfigError({ kind: 'notJson' }))).toEqual({ kind: 'notJson' });
    expect(problemOf(new TypeError('boom'))).toEqual({ kind: 'unreachable' });
  });
});

describe('renderRuntimeConfigError', () => {
  const containers: HTMLElement[] = [];
  afterEach(() => {
    for (const c of containers.splice(0)) c.remove();
  });

  it('replaces the root content with the page', async () => {
    const container = document.createElement('div');
    container.textContent = 'stale';
    document.body.append(container);
    containers.push(container);
    await act(async () => {
      renderRuntimeConfigError(container, new RuntimeConfigError({ kind: 'unreachable', status: 404 }));
    });
    expect(container.textContent).not.toContain('stale');
    expect(container.textContent).toContain('HTTP status 404');
  });
});
