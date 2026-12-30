// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The abort confirmation lists every run it is given that can be aborted, whatever date range
 * the list has loaded: it reads the selection, which keeps runs from other ranges.
 */

import { render, screen } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import AbortTestModal from '../AbortTestModal';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

describe('the abort confirmation', () => {
  it('lists every abortable run it is given', () => {
    render(
      <AbortTestModal
        visible
        onDismiss={() => undefined}
        onConfirm={() => undefined}
        selectedItems={[
          { testRunId: 'loaded-20261203-101010', testSetName: 'set', status: 'RUNNING' },
          { testRunId: 'other-range-20261101-090000', testSetName: 'set', status: 'QUEUED' },
          { testRunId: 'finished-20261203-111111', testSetName: 'set', status: 'COMPLETE' },
        ]}
      />,
      { wrapper: English },
    );
    expect(screen.getByText('loaded-20261203-101010', { exact: false })).toBeTruthy();
    expect(screen.getByText('other-range-20261101-090000', { exact: false })).toBeTruthy();
    expect(screen.queryByText('finished-20261203-111111', { exact: false })).toBeNull();
  });
});
