// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * "Save current edits as new profile" names the open profile as the copy's source
 * (`copyOf`), as Create profile does (#2366). The server then checks that source is
 * in the caller's scope and judges the copy's routing rules against that profile's,
 * so an Author copying a profile with its own routing rules is not refused for
 * routing rules they never touched.
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  saveAsNewVersion: vi.fn(),
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'claims-a', isActive: true }],
    loaded: true,
    loading: false,
    error: null,
    fetchVersions: vi.fn().mockResolvedValue([]),
    fetchVersion: vi.fn(),
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: state.saveAsNewVersion,
    getVersionOptions: () => [],
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: false, isAuthor: true, canWrite: true, allowedConfigVersions: ['claims-*'], loading: false }),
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
vi.mock('../ConfigBuilder', () => ({ default: () => <div data-testid="config-builder" /> }));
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

beforeEach(() => {
  state.saveAsNewVersion.mockReset().mockResolvedValue({ success: false, error: 'stop here' });
  state.graphql.mockReset().mockResolvedValue({
    data: {
      getConfigVersion: {
        success: true,
        Schema: JSON.stringify({ type: 'object', properties: {} }),
        Default: JSON.stringify({ extraction: { model: 'm' } }),
        Custom: JSON.stringify({}),
      },
    },
  });
});

afterEach(() => {
  window.location.hash = '';
});

describe('Save current edits as new profile', () => {
  it('names the open profile as the copy source', async () => {
    window.location.hash = '#/documents/config/claims-a';
    renderWithIntl(
      <MemoryRouter initialEntries={['/documents/config/claims-a']}>
        <Routes>
          <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
        </Routes>
      </MemoryRouter>,
    );
    await settle();
    await settle();
    const user = userEvent.setup();

    await user.click(await screen.findByRole('button', { name: /actions/i }));
    await user.click(await screen.findByText('Save current edits as new profile…'));
    const name = await screen.findByPlaceholderText('e.g., my-custom-config');
    await user.clear(name);
    await user.type(name, 'claims-b');
    await user.click(screen.getByRole('button', { name: 'Save as Profile' }));

    await waitFor(() => expect(state.saveAsNewVersion).toHaveBeenCalled());
    const [config, profile] = state.saveAsNewVersion.mock.calls[0];
    expect(profile).toBe('claims-b');
    expect(config.copyOf).toBe('claims-a');
  });
});
