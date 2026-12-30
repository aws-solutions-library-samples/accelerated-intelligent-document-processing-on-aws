// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Whose value is on screen, and whose confidence.
 *
 * From the UX review: a field a human had corrected still displayed
 * `Confidence: 100.0%` and was still labelled `Predicted:`. The model never
 * produced that text, so neither claim was about the value being shown —
 * hand-typed ground truth was being decorated with a score belonging to the value
 * it replaced, which is exactly backwards for a tool whose job is to establish
 * which values are trustworthy.
 */

import React from 'react';
import { createIntl, IntlProvider } from 'react-intl';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { valueSourceLabel } from '../../common/labels';
import FormFieldRenderer from '../FormFieldRenderer';
import JSONEditorTab from '../JSONEditorTab';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const en = createIntl({ locale: 'en', defaultLocale: 'en' });

/**
 * Confidence reaches the renderer through the assessment's explainability data,
 * keyed by field name — not through a `confidence` prop.
 */
const EXPLAINABILITY = [{ AccountNumber: { confidence: 1.0 }, RoutingNumber: { confidence: 1.0 } }];

const renderField = (overrides: Record<string, unknown> = {}) =>
  render(
    <FormFieldRenderer
      fieldKey="AccountNumber"
      value="123456"
      onChange={vi.fn()}
      isReadOnly={false}
      explainabilityInfo={EXPLAINABILITY}
      path={['AccountNumber']}
      {...overrides}
    />,
    { wrapper: English },
  );

/** The renderer keys edits off the canonical comparison path, not the raw key. */
const EDITED = new Map([['AccountNumber', true]]);

describe('FormFieldRenderer value provenance', () => {
  it('shows the model confidence for a value the model produced', () => {
    renderField();

    expect(screen.getByText(/Confidence: 100\.0%/)).toBeInTheDocument();
    expect(screen.getByText('Predicted:')).toBeInTheDocument();
  });

  it('drops the model confidence once a human has replaced the value', () => {
    renderField({ predictionChanges: EDITED });

    expect(screen.queryByText(/Confidence: 100\.0%/)).not.toBeInTheDocument();
    // Silence would be ambiguous — it could read as "no confidence data" — so the
    // reason the number is gone is stated.
    expect(screen.getByText(/the model's confidence no longer applies/i)).toBeInTheDocument();
  });

  it('stops calling an edited value "Predicted"', () => {
    renderField({ predictionChanges: EDITED });

    expect(screen.queryByText('Predicted:')).not.toBeInTheDocument();
    expect(screen.getByText('Your value:')).toBeInTheDocument();
  });

  it('marks only the edited table ROW, not every row in the column', () => {
    // The bug this exists for: the edited-path key used to drop array indices, so
    // LineItems[3].Rate became "LineItems.Rate" — which every row's Rate cell
    // computes too. One corrected cell relabelled the whole column "Your value:"
    // and suppressed the model's confidence on values nobody touched.
    const edited = new Set(['LineItems.3.Rate']);
    const explainability = [{ LineItems: [{ Rate: { confidence: 1.0 } }, { Rate: { confidence: 1.0 } }] }];

    const row3 = render(
      <FormFieldRenderer
        fieldKey="Rate"
        value="9.99"
        onChange={vi.fn()}
        isReadOnly={false}
        explainabilityInfo={explainability}
        path={['LineItems', 3, 'Rate']}
        editedFieldPaths={edited}
      />,
      { wrapper: English },
    );
    expect(row3.getByText('Your value:')).toBeInTheDocument();
    row3.unmount();

    const row4 = render(
      <FormFieldRenderer
        fieldKey="Rate"
        value="4.50"
        onChange={vi.fn()}
        isReadOnly={false}
        explainabilityInfo={explainability}
        path={['LineItems', 4, 'Rate']}
        editedFieldPaths={edited}
      />,
      { wrapper: English },
    );
    // An untouched row keeps the model's claim, because it is still the model's value.
    expect(row4.getByText('Predicted:')).toBeInTheDocument();
    expect(row4.queryByText('Your value:')).not.toBeInTheDocument();
  });

  it('does not suppress confidence on a field the user has not touched', () => {
    // The suppression must be per field, not per document: correcting one field
    // says nothing about the confidence of the other 277.
    renderField({ fieldKey: 'RoutingNumber', path: ['RoutingNumber'], predictionChanges: EDITED });

    expect(screen.getByText(/Confidence: 100\.0%/)).toBeInTheDocument();
    expect(screen.getByText('Predicted:')).toBeInTheDocument();
  });

  it('labels a test-set value (labelSource reviewed-human) as ground truth, not "Predicted"', () => {
    renderField({ valueLabel: valueSourceLabel(en, 'reviewed-human') });

    expect(screen.getByText('Ground truth:')).toBeInTheDocument();
    expect(screen.queryByText('Predicted:')).not.toBeInTheDocument();
  });

  it('keeps "Your value:" for an edited ground-truth value', () => {
    renderField({ valueLabel: valueSourceLabel(en, 'draft-machine'), predictionChanges: EDITED });

    expect(screen.getByText('Your value:')).toBeInTheDocument();
    expect(screen.queryByText('Ground truth:')).not.toBeInTheDocument();
  });

  it('passes the ground-truth label down to nested object and array fields', () => {
    render(
      <FormFieldRenderer
        fieldKey="Document Data"
        value={{ Holder: { Name: 'Ann' }, Accounts: ['123'] }}
        onChange={vi.fn()}
        isReadOnly={false}
        path={[]}
        valueLabel={valueSourceLabel(en, 'uploaded')}
      />,
      { wrapper: English },
    );

    expect(screen.getAllByText('Ground truth:')).toHaveLength(2);
    expect(screen.queryByText('Predicted:')).not.toBeInTheDocument();
  });

  it('marks an edit below the top level, given the edited paths at the root', () => {
    // The ground-truth editor passes editedFieldPaths at the root only. Neither
    // recursion forwarded it, so a nested edit fell back to the collapsed
    // predictionChanges key, which that editor never fills: the edited cell kept
    // "Predicted:" and the model's confidence.
    const explainability = [{ Holder: { Name: { confidence: 1.0 }, City: { confidence: 1.0 } } }];
    render(
      <FormFieldRenderer
        fieldKey="Document Data"
        value={{ Holder: { Name: 'Ann', City: 'Lyon' } }}
        onChange={vi.fn()}
        isReadOnly={false}
        path={[]}
        explainabilityInfo={explainability}
        editedFieldPaths={new Set(['Holder.Name'])}
      />,
      { wrapper: English },
    );

    expect(screen.getAllByText('Your value:')).toHaveLength(1);
    expect(screen.getAllByText('Predicted:')).toHaveLength(1);
    expect(screen.getAllByText(/Confidence: 100\.0%/)).toHaveLength(1);
  });
});

describe('valueSourceLabel', () => {
  it('uses prediction wording when there is no label source', () => {
    expect(valueSourceLabel(en, null)).toEqual({ value: 'Predicted:', changed: 'Your value:', panelTitle: 'Predicted Results' });
    expect(valueSourceLabel(en, undefined).value).toBe('Predicted:');
  });

  it.each(['draft-machine', 'reviewed-human', 'synthetic', 'uploaded'])('uses ground-truth wording for %s', (source) => {
    expect(valueSourceLabel(en, source)).toEqual({ value: 'Ground truth:', changed: 'Your value:', panelTitle: 'Ground truth' });
  });
});

describe('JSONEditorTab values panel title', () => {
  const renderTab = (props: Partial<React.ComponentProps<typeof JSONEditorTab>> = {}) =>
    render(
      <JSONEditorTab
        predictionData={{ inference_result: {} }}
        baselineData={null}
        isReadOnly
        showBaseline={false}
        isBaselineAvailable={false}
        loadingEvaluation={false}
        {...props}
      />,
      { wrapper: English },
    );

  it('defaults to "Predicted Results"', () => {
    renderTab();
    expect(screen.getByText('Predicted Results')).toBeInTheDocument();
  });

  it('shows the given title for ground truth', () => {
    renderTab({ predictionTitle: valueSourceLabel(en, 'reviewed-human').panelTitle });
    expect(screen.getByText('Ground truth')).toBeInTheDocument();
    expect(screen.queryByText('Predicted Results')).not.toBeInTheDocument();
  });
});
