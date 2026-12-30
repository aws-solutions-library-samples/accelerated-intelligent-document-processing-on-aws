// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Which Configuration Profile Capacity Planning reads for a caller whose
 * `allowedConfigVersions` scope excludes `default`.
 *
 * The profile list, role, settings and documents hooks are mocked at the module
 * boundary; `useConfiguration` runs for real over a mocked transport that refuses
 * `default` to a scoped caller and leaves every other profile pending, so the
 * assertions are on the profiles the page actually asks the API for.
 *
 * The last block holds every request until the test answers it, so it can make
 * an earlier request answer after a later one and assert which profile's
 * configuration the page then uses.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';

interface ListedVersion {
  versionName: string;
  isActive?: boolean;
}

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  list: { versions: [] as ListedVersion[], loaded: false, loading: true, error: null as string | null },
  role: { allowedConfigVersions: null as string[] | null, loading: false },
  refused: new Set<string>(),
}));

vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: state.graphql }),
}));

vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    ...state.list,
    getVersionOptions: () =>
      [...state.list.versions]
        .sort((a, b) => a.versionName.localeCompare(b.versionName))
        .map((v) => ({ label: v.isActive ? `${v.versionName} (Active)` : v.versionName, value: v.versionName })),
  }),
}));

vi.mock('../../../hooks/use-user-role', () => ({
  default: () => state.role,
}));

vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: {} }) }));

vi.mock('../../../contexts/documents', () => ({
  default: () => ({
    documents: [],
    isDocumentsListLoading: false,
    setIsDocumentsListLoading: vi.fn(),
    periodsToLoad: 1,
    setPeriodsToLoad: vi.fn(),
    customDateRange: null,
    setCustomDateRange: vi.fn(),
  }),
}));

vi.mock('../DocumentPickerModal', () => ({ default: () => null }));
vi.mock('../../common/DateRangeModal', () => ({ default: () => null }));

import CapacityPlanningLayout from '../CapacityPlanningLayout';

// The page's text is react-intl messages, so every render here is under English.
const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const SCOPE = ['tenant-a_*'];

const listAnswered = (versions: ListedVersion[]) => {
  state.list = { versions, loaded: true, loading: false, error: null };
};

const scopedTo = (scope: string[] | null) => {
  state.role = { allowedConfigVersions: scope, loading: false };
  state.refused = new Set(scope ? ['default'] : []);
};

const requestedProfiles = () => state.graphql.mock.calls.map(([args]) => args?.variables?.versionName).filter((name) => name !== undefined);

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const answer = (name: string) => ({
  data: {
    getConfigVersion: {
      success: true,
      Schema: JSON.stringify({ type: 'object', properties: {} }),
      Default: JSON.stringify({ classification: { combined: { llm: { model: `${name}-classifier` } } } }),
      Custom: JSON.stringify({}),
    },
  },
});

const holdEveryRequest = () => {
  const held = new Map<string, (value: unknown) => void>();
  state.graphql.mockImplementation(
    ({ variables }: { variables: { versionName: string } }) => new Promise((resolve) => held.set(variables.versionName, resolve)),
  );
  return (name: string, value: unknown) =>
    act(async () => {
      held.get(name)!(value);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
};

beforeEach(() => {
  vi.spyOn(console, 'log').mockImplementation(() => {});
  state.graphql.mockReset();
  state.graphql.mockImplementation(({ variables }: { variables?: { versionName?: string } }) => {
    const name = variables?.versionName ?? '';
    if (state.refused.has(name)) {
      return Promise.resolve({
        data: {
          getConfigVersion: {
            success: false,
            error: { type: 'Unauthorized', message: `Access denied: version '${name}' is not in your allowed scope` },
          },
        },
      });
    }
    return new Promise(() => {});
  });
  state.list = { versions: [], loaded: false, loading: true, error: null };
  scopedTo(null);
});

describe('CapacityPlanningLayout — a scoped caller', () => {
  it('reads only the in-scope profile it selects, never default', async () => {
    scopedTo(SCOPE);
    const { rerender } = render(<CapacityPlanningLayout />, { wrapper: English });
    await settle();
    expect(requestedProfiles()).toEqual([]);

    listAnswered([{ versionName: 'tenant-a_prod' }, { versionName: 'tenant-a_dev' }]);
    rerender(<CapacityPlanningLayout />);
    await settle();

    expect(requestedProfiles()).toEqual(['tenant-a_dev']);
  });

  it('says plainly that the scope holds no profile instead of saying the configuration is not loaded', async () => {
    scopedTo(SCOPE);
    listAnswered([]);
    render(<CapacityPlanningLayout />, { wrapper: English });
    await settle();

    expect(screen.getByText('No configuration profiles in your scope')).toBeInTheDocument();
    expect(screen.queryByText(/Configuration not loaded/)).not.toBeInTheDocument();
    expect(requestedProfiles()).toEqual([]);
  });
});

describe('CapacityPlanningLayout — an unscoped caller', () => {
  it('reads default on arrival, then the active profile once the list answers', async () => {
    const { rerender } = render(<CapacityPlanningLayout />, { wrapper: English });
    await settle();
    expect(requestedProfiles()).toEqual(['default']);

    listAnswered([{ versionName: 'default' }, { versionName: 'lending', isActive: true }]);
    rerender(<CapacityPlanningLayout />);
    await settle();

    expect(requestedProfiles()).toEqual(['default', 'lending']);
    expect(screen.queryByText('No configuration profiles in your scope')).not.toBeInTheDocument();
  });
});

describe('CapacityPlanningLayout — answers that arrive out of order', () => {
  it('uses the selected profile when default, asked for first, answers last', async () => {
    const release = holdEveryRequest();
    state.role = { allowedConfigVersions: null, loading: true };
    const { rerender } = render(<CapacityPlanningLayout />, { wrapper: English });
    await settle();
    listAnswered([{ versionName: 'default' }, { versionName: 'lending', isActive: true }]);
    rerender(<CapacityPlanningLayout />);
    await settle();
    state.role = { allowedConfigVersions: null, loading: false };
    rerender(<CapacityPlanningLayout />);
    await settle();
    expect(requestedProfiles()).toEqual(['default', 'lending']);

    await release('lending', answer('lending'));
    await release('default', answer('default'));

    expect(screen.getByText('Model: lending-classifier')).toBeInTheDocument();
    expect(screen.queryByText('Model: default-classifier')).not.toBeInTheDocument();
  });

  it('does not read default once it has selected a profile, even when the scope then reads as unrestricted', async () => {
    const release = holdEveryRequest();
    state.role = { allowedConfigVersions: null, loading: true };
    const { rerender } = render(<CapacityPlanningLayout />, { wrapper: English });
    await settle();
    listAnswered([{ versionName: 'tenant-a_dev', isActive: true }]);
    rerender(<CapacityPlanningLayout />);
    await settle();
    expect(requestedProfiles()).toEqual(['tenant-a_dev']);

    state.role = { allowedConfigVersions: null, loading: false };
    rerender(<CapacityPlanningLayout />);
    await settle();
    await release('tenant-a_dev', answer('tenant-a_dev'));

    expect(requestedProfiles()).toEqual(['tenant-a_dev']);
    expect(screen.getByText('Model: tenant-a_dev-classifier')).toBeInTheDocument();
    expect(screen.queryByText(/Configuration not loaded/)).not.toBeInTheDocument();
  });
});

describe('CapacityPlanningLayout — processing mode', () => {
  const answerWith = (config: Record<string, unknown>) => ({
    data: {
      getConfigVersion: {
        success: true,
        Schema: JSON.stringify({ type: 'object', properties: {} }),
        Default: JSON.stringify(config),
        Custom: JSON.stringify({}),
      },
    },
  });

  const renderWithProfile = async (config: Record<string, unknown>) => {
    const release = holdEveryRequest();
    listAnswered([{ versionName: 'profile', isActive: true }]);
    render(<CapacityPlanningLayout />, { wrapper: English });
    await settle();
    await release('profile', answerWith(config));
  };

  // use_bda is the flag's earlier name, which an older stack's API can still return.
  it.each([{ use_aws_blueprints: true }, { use_bda: true }])(
    'says a Blueprint-mode profile (%j) is not supported, and offers no pattern override',
    async (flag) => {
      await renderWithProfile(flag);

      expect(screen.getByText(/Blueprint mode is not supported/)).toBeInTheDocument();
      expect(screen.getByText(/processes documents with Amazon Bedrock Data Automation/)).toBeInTheDocument();
      expect(screen.queryByText(/No classification model configured/)).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /Pattern [123]/ })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Calculate Capacity Requirements' })).toBeDisabled();
    },
  );

  it('names Amazon Textract Insights for a Blueprint-mode profile that selects it', async () => {
    await renderWithProfile({ use_aws_blueprints: true, blueprint_service: 'textract-insights' });

    expect(screen.getByText(/processes documents with Amazon Textract Insights/)).toBeInTheDocument();
  });

  it('reads use_aws_blueprints off as Pipeline mode, whatever an earlier use_bda says', async () => {
    await renderWithProfile({ use_aws_blueprints: false, use_bda: true });

    expect(screen.queryByText(/Blueprint mode is not supported/)).not.toBeInTheDocument();
    expect(screen.getByText(/No classification model configured/)).toBeInTheDocument();
  });

  it('disables Calculate Capacity Requirements for an older configuration that names the flag use_bda', async () => {
    await renderWithProfile({ use_bda: true });

    expect(screen.getByText(/Blueprint mode is not supported/)).toBeInTheDocument();
    expect(screen.queryByText(/No classification model configured/)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Pattern [123]/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Calculate Capacity Requirements' })).toBeDisabled();
  });

  it('asks for a classification model on a pipeline-mode profile that names none', async () => {
    await renderWithProfile({ use_aws_blueprints: false });

    expect(screen.getByText(/No classification model configured/)).toBeInTheDocument();
    expect(screen.queryByText(/Blueprint mode is not supported/)).not.toBeInTheDocument();
  });

  it('shows neither alert for a pipeline-mode profile with a classification model', async () => {
    await renderWithProfile({ use_aws_blueprints: false, classification: { combined: { llm: { model: 'm' } } } });

    expect(screen.queryByText(/Blueprint mode is not supported/)).not.toBeInTheDocument();
    expect(screen.queryByText(/No classification model configured/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Calculate Capacity Requirements' })).toBeEnabled();
  });
});
