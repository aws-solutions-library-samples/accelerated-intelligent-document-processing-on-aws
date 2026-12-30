// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Validate and the tests docs link on a routing condition written as an expression
 * (IDP-0015 FR-13, FR-14). What has to hold: the expression links to the published
 * explanation of condition tests; Validate asks the server's routing validator with the
 * profile's unsaved classes and policy classes (and the table and routing rule ids), shows
 * a spinner, then Valid or Save's message with its column; a failed call is an error,
 * never a pass; the answer clears when the condition is edited; Validate is disabled while
 * the test is empty and absent when the editor is read-only.
 */

import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));

import { DOCS_BASE_URL } from '../../../constants/github';
import { validateRoutingCondition } from '../../../graphql/generated';
import RoutingConditionsEditor from '../RoutingConditionsEditor';
import RoutingRuleModal from '../RoutingRuleModal';
import type { RoutingCondition, RoutingRule } from '../routing-types';

// Unsaved lists, as the profile editor holds them: not what any saved profile has.
const CLASSES = [{ 'x-aws-idp-document-type': 'Invoice', properties: { Total: { type: 'number' } } }];
const POLICY_CLASSES = [{ 'x-aws-idp-policy-type': 'prior_auth', rule_properties: { coverage: {} } }];
// '>> 1000' is no guided shape, so the value is shown as an expression.
const BAD: RoutingCondition = { input: 'field_value', path: 'Invoice:Total', aggregate: 'any', test: '>> 1000' };

const Editor = ({ initial, readOnly = false, stage }: { initial: RoutingCondition[]; readOnly?: boolean; stage?: string }) => {
  const [conditions, setConditions] = React.useState(initial);
  return (
    <IntlProvider locale="en">
      <RoutingConditionsEditor
        conditions={conditions}
        onChange={setConditions}
        classes={CLASSES}
        policyClasses={POLICY_CLASSES}
        readOnly={readOnly}
        tableId="review-routing"
        ruleId="claims"
        stage={stage}
      />
    </IntlProvider>
  );
};

const validateButton = () => screen.queryByRole('button', { name: 'Validate condition 1' });
const clickValidate = async () => {
  await act(async () => {
    fireEvent.click(validateButton()!);
  });
};
const expression = () => screen.getByRole('textbox', { name: 'Expression of condition 1' }) as HTMLInputElement;
const alerts = () => createWrapper(document.body).findAllAlerts();
const validateCalls = () => graphql.mock.calls.filter(([arg]) => (arg as { query: unknown }).query === validateRoutingCondition);
const answer = (check: { valid: boolean; message?: string | null; column?: number | null }) =>
  graphql.mockResolvedValue({ data: { validateRoutingCondition: { message: null, column: null, ...check } } });

beforeEach(() => {
  document.body.innerHTML = '';
  graphql.mockReset();
});

describe('the tests docs link', () => {
  it('links an expression to the published explanation of condition tests', () => {
    render(<Editor initial={[BAD]} />);
    const link = screen.getByRole('link', { name: /How tests are written/ });
    expect(link.getAttribute('href')).toBe(`${DOCS_BASE_URL}/review-routing/#tests`);
  });
});

describe('Validate', () => {
  it('is disabled for a hook result, which the server checks only as the Review Routing step reads it', async () => {
    render(
      <Editor initial={[{ input: 'hook_result', path: 'ocr-scorer.ocr_quality', aggregate: 'any', test: '>> 1' }]} stage="post_ocr" />,
    );

    expect(validateButton()!.getAttribute('aria-disabled')).toBe('true');
    expect(screen.getByText('Validate cannot check this input. Saving the profile checks it.')).toBeTruthy();
    await clickValidate();
    expect(validateCalls()).toHaveLength(0);
  });

  it('sends the unsaved classes', async () => {
    answer({ valid: true });
    render(<Editor initial={[BAD]} />);
    await clickValidate();

    expect(validateCalls()).toHaveLength(1);
    const variables = (validateCalls()[0][0] as { variables: Record<string, unknown> }).variables;
    expect(JSON.parse(variables.condition as string)).toEqual(BAD);
    expect(JSON.parse(variables.classes as string)).toEqual(CLASSES);
    expect(JSON.parse(variables.policyClasses as string)).toEqual(POLICY_CLASSES);
    expect(variables.tableId).toBe('review-routing');
    expect(variables.ruleId).toBe('claims');
  });

  it('shows a spinner while the server checks, then Valid', async () => {
    let resolve: (value: unknown) => void = () => undefined;
    graphql.mockReturnValue(new Promise((r) => (resolve = r)));
    render(<Editor initial={[{ ...BAD, test: '> 1000, < 5000' }]} />);
    await clickValidate();

    expect(screen.getByText('Validating')).toBeInTheDocument();
    expect(validateButton()!.hasAttribute('disabled') || validateButton()!.getAttribute('aria-disabled') === 'true').toBe(true);
    await act(async () => resolve({ data: { validateRoutingCondition: { valid: true, message: null, column: null } } }));

    expect(screen.queryByText('Validating')).toBeNull();
    const valid = createWrapper(document.body).findStatusIndicator()!;
    expect(valid.getElement().textContent).toBe('Valid');
    expect(alerts()).toHaveLength(0);
  });

  it('shows Save’s message and the column for an invalid condition', async () => {
    const message =
      "Routing table 'review-routing', rule 'claims', input 'field_value Invoice:Total': the test is not valid: unexpected '>'";
    answer({ valid: false, message, column: 2 });
    render(<Editor initial={[BAD]} />);
    await clickValidate();

    const [alert] = alerts();
    expect(alert.findRootElement().getElement().className).toMatch(/type-error/);
    expect(alert.findHeader()!.getElement().textContent).toBe('Save would refuse this condition');
    const content = alert.findContent().getElement();
    expect(within(content).getByText(message)).toBeInTheDocument();
    expect(within(content).getByText('The error is at column 2 of the test.')).toBeInTheDocument();
    expect(screen.queryByText('Valid')).toBeNull();
  });

  it('says nothing of a column the server did not report', async () => {
    answer({ valid: false, message: 'this input needs a path', column: null });
    render(<Editor initial={[BAD]} />);
    await clickValidate();

    expect(alerts()[0].findContent().getElement().textContent).toBe('this input needs a path');
  });

  it('shows a failed call as an error, never as a pass', async () => {
    graphql.mockRejectedValue(new Error('Network down'));
    render(<Editor initial={[BAD]} />);
    await clickValidate();

    const [alert] = alerts();
    expect(alert.findRootElement().getElement().className).toMatch(/type-error/);
    expect(alert.findHeader()!.getElement().textContent).toBe('The condition was not validated');
    expect(alert.findContent().getElement().textContent).toBe('Failed to validate the condition: Network down');
    expect(screen.queryByText('Valid')).toBeNull();
  });

  it('clears the answer when the condition is edited', async () => {
    answer({ valid: false, message: 'the test is not valid', column: 1 });
    render(<Editor initial={[BAD]} />);
    await clickValidate();
    expect(alerts()).toHaveLength(1);

    act(() => {
      fireEvent.change(expression(), { target: { value: '> 1000' } });
    });
    expect(alerts()).toHaveLength(0);
    expect(screen.queryByText('Valid')).toBeNull();
  });

  it('is disabled while the test is empty, and offered only while the value is an expression', () => {
    render(<Editor initial={[{ ...BAD, test: '' }]} />);
    // An empty number test opens on the guided controls, which have no Validate.
    expect(validateButton()).toBeNull();
    act(() => {
      fireEvent.click(screen.getByRole('button', { name: 'Edit as expression' }));
    });
    const button = validateButton()!;
    expect(button.hasAttribute('disabled') || button.getAttribute('aria-disabled') === 'true').toBe(true);
  });

  it('read-only hides it', () => {
    render(<Editor initial={[BAD]} readOnly />);
    expect(validateButton()).toBeNull();
    // The docs link stays: reading a test is helped by it too.
    expect(screen.getByRole('link', { name: /How tests are written/ })).toBeTruthy();
  });
});

describe('Validate in the routing rule dialog', () => {
  const RULE: RoutingRule = {
    id: 'claims-over-1000',
    label: 'Claims over 1000',
    enabled: true,
    conditions: [BAD],
    actions: [{ type: 'review_queue', queue: 'claims' }],
    reason: '',
  };

  it('names the table and the routing rule being edited', async () => {
    answer({ valid: true });
    render(
      <IntlProvider locale="en">
        <RoutingRuleModal
          visible
          rule={RULE}
          otherIds={[]}
          queues={[{ id: 'claims', name: 'Claims' }]}
          classes={CLASSES}
          policyClasses={POLICY_CLASSES}
          tableId="review-routing"
          onSave={vi.fn()}
          onDismiss={vi.fn()}
        />
      </IntlProvider>,
    );
    await clickValidate();

    const variables = (validateCalls()[0][0] as { variables: Record<string, unknown> }).variables;
    expect(variables.tableId).toBe('review-routing');
    expect(variables.ruleId).toBe('claims-over-1000');
    expect(JSON.parse(variables.classes as string)).toEqual(CLASSES);
  });
});
