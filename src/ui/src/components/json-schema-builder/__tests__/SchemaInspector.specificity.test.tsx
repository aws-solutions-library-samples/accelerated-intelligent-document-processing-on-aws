// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The rule inspector warns about a rule that may hold values from one document, and
// "Mark as reviewed" writes the mark the server reads.
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import SchemaInspector from '../SchemaInspector';
import { X_AWS_IDP_SPECIFICITY_REVIEWED } from '../../../constants/schemaConstants';
import type { PolicyRuleFinding } from '../utils/specificity';

const TEXT = 'Is the statement dated 10/31/2024?';
const FINDING: PolicyRuleFinding = {
  policyType: 'statement_checks',
  rule: 'dated',
  description: TEXT,
  triggers: [{ kind: 'DATE', text: '10/31/2024' }],
  reviewed: false,
  message: "Rule 'dated' may hold values from one document: 10/31/2024",
};

const renderInspector = (attribute: Record<string, unknown>, onUpdate = vi.fn()) => {
  render(
    <SchemaInspector
      selectedClass={{ id: 'c1', name: 'statement_checks', attributes: { properties: {}, required: [] } } as never}
      selectedAttribute={{ type: 'string', description: TEXT, ...attribute } as never}
      selectedAttributeName="dated"
      onUpdate={onUpdate}
      isRuleSchema
      specificityFinding={FINDING}
    />,
  );
  return onUpdate;
};

describe('SchemaInspector document-specific warning', () => {
  it('lists the triggers and marks the rule as reviewed for its current text', () => {
    const onUpdate = renderInspector({});
    expect(screen.getByText('This rule may hold values from one document')).toBeInTheDocument();
    expect(screen.getByText('10/31/2024')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mark as reviewed' }));
    expect(onUpdate).toHaveBeenCalledWith({ [X_AWS_IDP_SPECIFICITY_REVIEWED]: { name: 'dated', description: TEXT } });
  });

  it('shows a reviewed rule as reviewed, with no warning', () => {
    renderInspector({ [X_AWS_IDP_SPECIFICITY_REVIEWED]: { name: 'dated', description: TEXT } });
    expect(screen.getByText('Marked as reviewed')).toBeInTheDocument();
    expect(screen.queryByText('This rule may hold values from one document')).not.toBeInTheDocument();
  });

  it('shows nothing once the rule was reworded', () => {
    renderInspector({ description: 'Is the statement dated within its period?' });
    expect(screen.queryByText('This rule may hold values from one document')).not.toBeInTheDocument();
    expect(screen.queryByText('Marked as reviewed')).not.toBeInTheDocument();
  });
});
