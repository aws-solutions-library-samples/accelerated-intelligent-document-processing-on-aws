// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A save the server refuses (a hook-only profile that names a Bedrock model, for
 * example) keeps the editor, with the user's edit in it, and shows the server's reason
 * in the save's alert. The page's load error, which replaces the whole page with
 * "Error loading configuration", is for a profile that could not be read.
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

type BuilderProps = Record<string, unknown> & { onChange: (values: Record<string, unknown>) => void; formValues: Record<string, unknown> };

const REFUSAL =
  "This configuration profile is hook-only (model_routing.require_lambda_hook), so every model call must go through a LambdaHook: extraction.model is 'us.amazon.nova-pro-v1:0'.";

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  builder: [] as Record<string, unknown>[],
  fetchVersions: vi.fn(),
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'mine', isActive: true }],
    loaded: true,
    loading: false,
    error: null,
    fetchVersions: state.fetchVersions,
    fetchVersion: vi.fn(),
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
    getVersionOptions: () => [],
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, canWrite: true, allowedConfigVersions: null, loading: false }),
}));
vi.mock('../../../hooks/use-configuration-library', () => ({ default: () => ({ listConfigurations: vi.fn(), getFile: vi.fn() }) }));
vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: {} }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: vi.fn() }),
}));
vi.mock('../ConfigBuilder', () => ({
  default: (props: Record<string, unknown>) => {
    state.builder.push(props);
    return <div data-testid="config-builder" />;
  },
}));
vi.mock('../PromptPreview', () => ({ default: () => null }));
vi.mock('../ConfigurationVersionsTable', () => ({ default: () => null }));
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import ConfigurationLayout from '../ConfigurationLayout';

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
const builder = (): BuilderProps => state.builder.at(-1) as BuilderProps;

const renderPage = async (): Promise<void> => {
  window.location.hash = '#/documents/config/mine';
  renderWithIntl(
    <MemoryRouter initialEntries={['/documents/config/mine']}>
      <Routes>
        <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
      </Routes>
    </MemoryRouter>,
  );
  await settle();
  await settle();
};

beforeEach(() => {
  state.builder = [];
  state.fetchVersions.mockReset().mockResolvedValue([]);
  state.graphql.mockReset().mockImplementation(({ query }: { query: string }) => {
    if (query.includes('updateConfiguration')) {
      return Promise.resolve({ data: { updateConfiguration: { success: false, error: { type: 'ValidationError', message: REFUSAL } } } });
    }
    return Promise.resolve({
      data: {
        getConfigVersion: {
          success: true,
          Schema: JSON.stringify({ type: 'object', properties: {} }),
          Default: JSON.stringify({ model_routing: { require_lambda_hook: false }, extraction: { model: 'us.amazon.nova-pro-v1:0' } }),
          Custom: JSON.stringify({}),
        },
      },
    });
  });
});

afterEach(() => {
  window.location.hash = '';
});

describe('a save the server refuses', () => {
  it("keeps the editor with the edit, and shows the server's reason in the save alert", async () => {
    await renderPage();
    const edited = { ...builder().formValues, model_routing: { require_lambda_hook: true } };
    act(() => builder().onChange(edited));

    const save = await screen.findByRole('button', { name: 'Save changes' });
    await waitFor(() => expect(save).not.toBeDisabled());
    await act(async () => {
      save.click();
    });
    await settle();

    expect(await screen.findByText(REFUSAL)).toBeInTheDocument();
    expect(screen.getByText('Error saving configuration')).toBeInTheDocument();
    expect(screen.queryByText('Error loading configuration')).toBeNull();
    expect(screen.getByTestId('config-builder')).toBeInTheDocument();
    expect(builder().formValues.model_routing).toEqual({ require_lambda_hook: true });
  });
});
