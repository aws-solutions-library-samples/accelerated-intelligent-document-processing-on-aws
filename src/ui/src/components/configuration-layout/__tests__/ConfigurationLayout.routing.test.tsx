// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What the configuration page hands the editor for the Routing Rules tab: the profile's
 * `routing` section out of the form, who may change it, the classes its conditions can
 * name, the form's values its warnings are read from, and a change put back into the
 * form. The Policy Schema and Routing Rules tabs are shown whatever the deployment's
 * pattern setting says.
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

type BuilderProps = Record<string, unknown> & { onRoutingChange: (routing: unknown) => void; formValues: Record<string, unknown> };

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  isAdmin: true,
  settings: {} as Record<string, unknown>,
  builder: [] as Record<string, unknown>[],
  versions: [] as Record<string, unknown>[],
  history: null as { onRestored: () => void } | null,
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: state.versions,
    loaded: true,
    loading: false,
    error: null,
    fetchVersions: vi.fn(),
    fetchVersion: vi.fn(),
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
    getVersionOptions: () => [],
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: state.isAdmin, canWrite: true, allowedConfigVersions: null, loading: false }),
}));
vi.mock('../../../hooks/use-configuration-library', () => ({ default: () => ({ listConfigurations: vi.fn(), getFile: vi.fn() }) }));
vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: state.settings }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: vi.fn() }),
}));
vi.mock('../ConfigBuilder', () => ({
  default: (props: Record<string, unknown>) => {
    state.builder.push(props);
    return null;
  },
}));
vi.mock('../PromptPreview', () => ({ default: () => null }));
vi.mock('../ConfigurationVersionsTable', () => ({ default: () => null }));
vi.mock('../ConfigRevisionHistoryPanel', () => ({
  default: (props: { onRestored: () => void }) => {
    state.history = props;
    return null;
  },
}));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import ConfigurationLayout from '../ConfigurationLayout';

const ROUTING = {
  tables: [
    {
      id: 'review-routing',
      rules: [
        {
          id: 'claims-first',
          label: 'Claims',
          enabled: true,
          conditions: [],
          actions: [{ type: 'review_queue', queue: 'claims' }],
          reason: 'Claims are reviewed.',
        },
      ],
      default_outcome: { actions: [], reason: '' },
    },
  ],
  max_consecutive_placements: 3,
};
const CLASSES = [{ 'x-aws-idp-document-type': 'Invoice', properties: { Total: { type: 'number' } } }];
const POLICY_CLASSES = [{ 'x-aws-idp-policy-type': 'prior_auth', rule_properties: { coverage: {} } }];

const VERSIONS = [
  { versionName: 'default', isActive: true },
  { versionName: 'claims', isActive: false },
  { versionName: 'lending-package-pipeline', isActive: false, managed: true },
];

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderPage = async (profile = 'default'): Promise<void> => {
  window.location.hash = `#/documents/config/${profile}`;
  renderWithIntl(
    <MemoryRouter initialEntries={[window.location.hash.slice(1)]}>
      <Routes>
        <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
      </Routes>
    </MemoryRouter>,
  );
  await settle();
  await settle();
};
const builder = (): BuilderProps => state.builder.at(-1) as BuilderProps;

beforeEach(() => {
  state.builder = [];
  state.history = null;
  state.isAdmin = true;
  state.settings = {};
  state.versions = VERSIONS;
  state.graphql.mockReset().mockResolvedValue({
    data: {
      getConfigVersion: {
        success: true,
        Schema: JSON.stringify({ type: 'object', properties: {} }),
        Default: JSON.stringify({
          routing: ROUTING,
          classes: CLASSES,
          policy_classes: POLICY_CLASSES,
          hitl: { enabled: true },
          rule_validation: { enabled: false },
        }),
        Custom: JSON.stringify({}),
      },
    },
  });
});

afterEach(() => {
  window.location.hash = '';
});

describe('the Routing Rules tab on the configuration page', () => {
  it('is given the routing section of the profile and the classes its conditions can name', async () => {
    await renderPage();

    expect(builder().showRoutingTab).toBe(true);
    expect(builder().routing).toEqual(ROUTING);
    expect(builder().classes).toEqual(CLASSES);
    expect(builder().policyClasses).toEqual(POLICY_CLASSES);
    expect(builder().routingServerError).toBeNull();
  });

  it('is given, in the form values, what its warnings are read from', async () => {
    await renderPage();

    // Review Routing (hitl.enabled), and whether policy rule validation runs.
    expect(builder().formValues.hitl).toEqual({ enabled: true });
    expect(builder().formValues.rule_validation).toEqual({ enabled: false });
    expect(builder().formValues.policy_classes).toEqual(POLICY_CLASSES);
  });

  it('can be changed by an Admin', async () => {
    await renderPage('claims');

    expect(builder().routingReadOnly).toBe(false);
  });

  // `default` and the stack-managed profiles cannot be saved, so nothing on them is editable.
  it.each(['default', 'lending-package-pipeline'])('is read-only on %s, even for an Admin', async (profile) => {
    await renderPage(profile);

    expect(builder().routingReadOnly).toBe(true);
  });

  it('is read-only for another role', async () => {
    state.isAdmin = false;
    await renderPage('claims');

    expect(builder().routingReadOnly).toBe(true);
    expect(builder().routing).toEqual(ROUTING);
  });

  it('puts a change into the form and leaves the rest of it alone', async () => {
    await renderPage('claims');
    const changed = { ...ROUTING, max_consecutive_placements: 5 };

    act(() => builder().onRoutingChange(changed));

    expect(builder().routing).toEqual(changed);
    expect(builder().formValues.routing).toEqual(changed);
    expect(builder().formValues.classes).toEqual(CLASSES);
  });

  it('is shown, with Policy Schema, whatever the pattern setting of the deployment says', async () => {
    state.settings = { IDPPattern: 'Pattern1 - Packet or Media processing with Bedrock Data Automation (BDA)' };
    await renderPage();

    expect(builder().showRuleSchema).toBe(true);
    expect(builder().showRoutingTab).toBe(true);
  });
});

describe('a save the server refuses', () => {
  const REFUSAL =
    "Routing table 'review-routing', rule 'claims-first': the review queue 'claims' does not exist, or it is not a production queue";
  const PROFILE = {
    success: true,
    Schema: JSON.stringify({ type: 'object', properties: {} }),
    Default: JSON.stringify({ routing: ROUTING, classes: CLASSES, hitl: { enabled: true } }),
    Custom: JSON.stringify({}),
  };
  // The API answers a refused save with success false and the reason (a 200, not an error).
  const answer = (refusal: string) => (request: { variables: Record<string, unknown> }) =>
    Promise.resolve(
      'customConfig' in request.variables
        ? { data: { updateConfiguration: { success: false, error: { type: 'ValidationError', message: refusal } } } }
        : { data: { getConfigVersion: PROFILE } },
    );

  const editAndSave = async (): Promise<typeof ROUTING> => {
    await renderPage('claims');
    const changed = { ...ROUTING, max_consecutive_placements: 5 };
    act(() => builder().onRoutingChange(changed));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    });
    await settle();
    return changed;
  };

  it('keeps the editor and its edits, and shows the refusal on the Routing Rules tab', async () => {
    state.graphql.mockReset().mockImplementation(answer(REFUSAL));

    const changed = await editAndSave();

    expect(screen.queryByText('Error loading configuration')).toBeNull();
    expect(builder().routingServerError).toBe(REFUSAL);
    expect(builder().formValues.routing).toEqual(changed);
    expect(screen.getByText('Error saving configuration')).toBeTruthy();
    expect(screen.getByText(REFUSAL)).toBeTruthy();
  });

  // A reload drops the edits the refusal was about, so it drops the refusal too.
  const expectNoRefusal = (): void => {
    expect(screen.queryByText('Error saving configuration')).toBeNull();
    expect(screen.queryByText(REFUSAL)).toBeNull();
    expect(builder().routingServerError).toBeNull();
    expect(builder().formValues.routing).toEqual(ROUTING);
  };

  it('is cleared, on the page and on the Routing Rules tab, when the edits are discarded', async () => {
    state.graphql.mockReset().mockImplementation(answer(REFUSAL));
    await editAndSave();
    expect(builder().routingServerError).toBe(REFUSAL);

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Discard changes' }));
    });
    await settle();

    expectNoRefusal();
  });

  it('is cleared when the profile is loaded again with Refresh', async () => {
    state.graphql.mockReset().mockImplementation(answer(REFUSAL));
    await editAndSave();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
    });
    await settle();

    expectNoRefusal();
  });

  it('is cleared when a revision is restored, which loads the profile again', async () => {
    state.graphql.mockReset().mockImplementation(answer(REFUSAL));
    await editAndSave();
    const menu = createWrapper(document.body)
      .findAllButtonDropdowns()
      .find((dropdown) => (dropdown.findNativeButton().getElement().textContent ?? '').includes('Actions'))!;
    act(() => menu.openDropdown());
    act(() => menu.findItemById('revision-history')!.click());

    await act(async () => state.history!.onRestored());
    await settle();

    expectNoRefusal();
  });

  it('shows the reason of a refusal that is not about routing above the editor, and none on the tab', async () => {
    state.graphql.mockReset().mockImplementation(answer('The classes section is not valid'));

    await editAndSave();

    expect(screen.queryByText('Error loading configuration')).toBeNull();
    expect(builder().routingServerError).toBeNull();
    expect(screen.getByText('The classes section is not valid')).toBeTruthy();
  });
});

describe('Retry after a failed load', () => {
  it('loads the profile of the page again', async () => {
    state.graphql.mockReset().mockResolvedValue({ data: { getConfigVersion: { success: false, error: { message: 'Throttled' } } } });
    await renderPage('claims');
    expect(screen.getByText('Error loading configuration')).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    });

    const retried = state.graphql.mock.calls.at(-1)![0] as { variables: Record<string, unknown> };
    expect(retried.variables).toEqual({ versionName: 'claims' });
  });
});

describe('the form on a profile that cannot be saved', () => {
  // The toggles of `default` and of a stack-managed profile responded to a click, and only a
  // greyed Save changes and the banner said the change could not be kept (#3062).
  it.each(['default', 'lending-package-pipeline'])('is read-only on %s', async (profile) => {
    await renderPage(profile);

    expect(builder().readOnly).toBe(true);
    expect(builder().onChange).toBeUndefined();
    expect(builder().onResetToDefault).toBeNull();
  });

  it('is editable on a custom profile', async () => {
    await renderPage('claims');

    expect(builder().readOnly).toBe(false);
    expect(typeof builder().onChange).toBe('function');
  });
});
