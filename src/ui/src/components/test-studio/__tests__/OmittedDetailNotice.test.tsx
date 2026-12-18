// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The notice on a run's results page that says which detailed metrics were not
 * stored because of their size (#2687). Without it, an empty Field Metrics panel
 * on such a run reads the same as one on a run that produced no field metrics.
 */
import { screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import OmittedDetailNotice from '../OmittedDetailNotice';

describe('OmittedDetailNotice', () => {
  it('renders nothing for a run whose metrics were all stored', () => {
    for (const omittedDetail of [undefined, null, [], ['notADetailKey'], 'fieldMetrics']) {
      const { container, unmount } = renderWithIntl(<OmittedDetailNotice omittedDetail={omittedDetail} />);
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
  });

  it('names the one panel whose metrics were not stored', () => {
    renderWithIntl(<OmittedDetailNotice omittedDetail={['fieldMetrics']} />);
    expect(screen.getByText('Some detailed metrics for this run were too large to store')).toBeInTheDocument();
    expect(screen.getByText(/^The field metrics panel is empty because its metrics/)).toBeInTheDocument();
    expect(screen.getByText(/cost, accuracy, weighted score and confidence figures are complete/)).toBeInTheDocument();
  });

  it('lists several panels in the order given, and leaves out a name it has no label for', () => {
    renderWithIntl(<OmittedDetailNotice omittedDetail={['confidenceMetrics', 'somethingNew', 'fieldMetrics', 'costBreakdown']} />);
    expect(
      screen.getByText(/^The confidence calibration, field metrics, and cost breakdown panels are empty because their metrics/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/somethingNew/)).not.toBeInTheDocument();
  });
});
