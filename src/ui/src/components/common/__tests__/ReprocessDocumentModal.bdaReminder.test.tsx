// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The reprocess dialog's "Sync blueprints to project" reminder follows the selected
 * configuration profile's Blueprint-mode flag (`use_aws_blueprints`, or `use_bda` from an
 * older stack), and only once that profile's configuration has loaded. It names the
 * Blueprint service the profile selects.
 *
 * `useConfiguration` is replaced by a stand-in with the real hook's timing: a new
 * profile loads asynchronously, the previous profile's configuration stays in place
 * until the answer arrives, and a failed read sets `error` and leaves it in place.
 * Those are the states in which the dialog could otherwise answer for the wrong
 * profile.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';

const state = vi.hoisted(() => ({
  configs: {} as Record<string, Record<string, unknown>>,
}));

vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [
      { versionName: 'bda-profile', isActive: true },
      { versionName: 'pipeline-profile' },
      { versionName: 'unreadable' },
      { versionName: 'legacy-profile' },
      { versionName: 'switched-off-profile' },
      { versionName: 'textract-profile' },
    ],
    getVersionOptions: () => [
      { label: 'bda-profile (Active)', value: 'bda-profile' },
      { label: 'pipeline-profile', value: 'pipeline-profile' },
      { label: 'unreadable', value: 'unreadable' },
      { label: 'legacy-profile', value: 'legacy-profile' },
      { label: 'switched-off-profile', value: 'switched-off-profile' },
      { label: 'textract-profile', value: 'textract-profile' },
    ],
  }),
}));

vi.mock('../../../hooks/use-configuration', async () => {
  const { useEffect, useState } = await import('react');
  const useConfigurationMock = (versionName: string | null) => {
    const [hook, setHook] = useState<{ mergedConfig: Record<string, unknown> | null; loading: boolean; error: string | null }>({
      mergedConfig: null,
      loading: true,
      error: null,
    });
    useEffect(() => {
      if (versionName === null) return undefined;
      setHook((prev) => ({ ...prev, loading: true, error: null }));
      const timer = setTimeout(() => {
        const config = state.configs[versionName];
        setHook((prev) =>
          config ? { mergedConfig: config, loading: false, error: null } : { ...prev, loading: false, error: 'read failed' },
        );
      }, 10);
      return () => clearTimeout(timer);
    }, [versionName]);
    return hook;
  };
  return { default: useConfigurationMock };
});

vi.mock('../ConfigRevisionSelector', () => ({ default: () => null }));
// The dialog also asks which steps the run can start at; that is not what this suite is about.
vi.mock('../../run-plan/run-plan-api', () => ({ getReprocessOptions: async () => [] }));

import ReprocessDocumentModal from '../ReprocessDocumentModal';

const REMINDER = /Sync blueprints to project/;

const dialog = (visible: boolean, configVersion: string) => (
  <ReprocessDocumentModal
    visible={visible}
    onDismiss={vi.fn()}
    onConfirm={vi.fn()}
    selectedItems={[{ objectKey: 'doc.pdf', configVersion } as unknown as { objectKey: string }]}
  />
);

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const settle = (ms = 30) =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });

beforeEach(() => {
  state.configs = {
    'bda-profile': { use_aws_blueprints: true },
    'pipeline-profile': { use_aws_blueprints: false },
    'legacy-profile': { use_bda: true },
    'switched-off-profile': { use_aws_blueprints: false, use_bda: true },
    'textract-profile': { use_aws_blueprints: true, blueprint_service: 'textract-insights' },
  };
});

describe('ReprocessDocumentModal — Sync blueprints to project reminder', () => {
  it('names Amazon Bedrock Data Automation for a profile that selects no service', async () => {
    render(dialog(true, 'bda-profile'), { wrapper: English });
    await settle();
    expect(screen.getByText(/blueprints of the Amazon Bedrock Data Automation project/)).toBeInTheDocument();
  });

  it('names Amazon Textract Insights for a profile that selects it', async () => {
    render(dialog(true, 'textract-profile'), { wrapper: English });
    await settle();
    expect(screen.getByText(/blueprints of the Amazon Textract Insights project/)).toBeInTheDocument();
  });

  it('shows the reminder for an older configuration that names the flag use_bda', async () => {
    render(dialog(true, 'legacy-profile'), { wrapper: English });
    await settle();
    expect(screen.getByText(REMINDER)).toBeInTheDocument();
  });

  it('does not show it when use_aws_blueprints is off, whatever an earlier use_bda says', async () => {
    render(dialog(true, 'switched-off-profile'), { wrapper: English });
    await settle();
    expect(screen.queryByText(REMINDER)).not.toBeInTheDocument();
  });

  it('shows the reminder once a BDA-mode profile has loaded', async () => {
    render(dialog(true, 'bda-profile'), { wrapper: English });
    expect(screen.queryByText(REMINDER)).not.toBeInTheDocument();

    await settle();
    expect(screen.getByText(REMINDER)).toBeInTheDocument();
  });

  it('does not show it for a pipeline-mode profile', async () => {
    render(dialog(true, 'pipeline-profile'), { wrapper: English });
    await settle();

    expect(screen.queryByText(REMINDER)).not.toBeInTheDocument();
  });

  it("does not show the previous profile's answer while the next profile loads", async () => {
    const { rerender } = render(dialog(true, 'bda-profile'), { wrapper: English });
    await settle();
    expect(screen.getByText(REMINDER)).toBeInTheDocument();

    rerender(dialog(false, 'bda-profile'));
    await settle(0);
    rerender(dialog(true, 'pipeline-profile'));
    await settle(0);
    expect(screen.queryByText(REMINDER)).not.toBeInTheDocument();

    await settle();
    expect(screen.queryByText(REMINDER)).not.toBeInTheDocument();
  });

  it("does not show the previous profile's answer when the next profile cannot be read", async () => {
    const { rerender } = render(dialog(true, 'bda-profile'), { wrapper: English });
    await settle();
    expect(screen.getByText(REMINDER)).toBeInTheDocument();

    rerender(dialog(false, 'bda-profile'));
    await settle(0);
    rerender(dialog(true, 'unreadable'));
    await settle();

    expect(screen.queryByText(REMINDER)).not.toBeInTheDocument();
  });
});
