// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The results page's load error (ruling 34). It shows the server's text, the text develop showed and the one the
 * page reads to tell a run still processing, worded by `describeServerText` as the draft-labeling start error is
 * (C3). In English that is the server's text as sent, also for an error that carries its own message as well; under
 * fr-CA a code the UI knows reads in French, and an error the UI raised itself (`UiError`) is still worded. The
 * French is read from the committed `fr-CA.json`.
 */
import { screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import frCA from '../../../i18n/fr-CA.json';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun: () => {} }) }));

import { getTestRun } from '../../../graphql/generated';
import { raisedErrorMessages, UiError } from '../../../hooks/utils/graphql-error';
import TestResults from '../TestResults';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const OWN = 'Network error';

/** Loading the run fails with an error that carries both texts: its own message and the server's list. */
const failLoading = (serverText: string): void => {
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === getTestRun) throw Object.assign(new Error(OWN), { errors: [{ message: serverText }] });
    return { data: { getTestSets: [] } };
  });
};

afterEach(() => {
  graphql.mockReset();
});

describe("the results page's load error", () => {
  it("shows the server's text in English, as develop did, not the error's own message", async () => {
    failLoading('Test run run-1 was not found');
    renderWithIntl(<TestResults testRunId="run-1" />);
    expect(await screen.findByText('Test run run-1 was not found')).toBeInTheDocument();
    expect(screen.queryByText(OWN)).toBeNull();
  });

  it('words a code the UI knows in French under fr-CA', async () => {
    failLoading('NOT_FOUND: Test run run-1');
    renderWithIntl(<TestResults testRunId="run-1" />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    // The catalog puts a no-break space before the colon; the query reads every space as one.
    const french = FR['common.apiError.code.notFound'].replace('{detail}', 'Test run run-1').replace(/\s+/g, ' ');
    expect(await screen.findByText(french)).toBeInTheDocument();
    expect(screen.queryByText(OWN)).toBeNull();
  });

  it('keeps wording an error the UI raised itself in French under fr-CA', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === getTestRun) throw new UiError(raisedErrorMessages.noIdToken, { client: 'restClient' });
      return { data: { getTestSets: [] } };
    });
    renderWithIntl(<TestResults testRunId="run-1" />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    const french = FR['common.apiError.noIdToken'].replace('{client}', 'restClient').replace(/\s+/g, ' ');
    expect(await screen.findByText(french)).toBeInTheDocument();
  });
});
