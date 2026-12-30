// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Routing Rules tab of a profile with several routing tables: one widget per table in
 * run order, the header of each (label, Runs after, order, on or off, More actions, Add
 * routing rule), adding and deleting a table, and where a refusal from the server shows.
 */

import React from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import createWrapper, { type ContainerWrapper } from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const listReviewQueues = vi.fn();
vi.mock('../../review-queues/reviewer-assignment', () => ({ listReviewQueues: () => listReviewQueues() }));
const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...args: unknown[]) => graphql(...args) }) }));

import RoutingLayout from '../RoutingLayout';
import type { RoutingConfig, RoutingRule, RoutingTable } from '../routing-types';

const rule = (id: string): RoutingRule => ({
  id,
  label: '',
  enabled: true,
  conditions: [],
  actions: [{ type: 'review_queue', queue: 'default' }],
  reason: '',
});
const table = (id: string, stage: string, extra: Partial<RoutingTable> = {}): RoutingTable => ({
  id,
  stage,
  hit_policy: 'FIRST',
  engine: 'builtin',
  rules: [],
  default_outcome: { actions: [], reason: '' },
  ...extra,
});
const SECTION: RoutingConfig = {
  tables: [
    table('review-routing', 'after_policy_rule_validation', { rules: [rule('claims')] }),
    table('statement-checks', 'post_classification', { enabled: false }),
    table('ocr-quality', 'post_ocr', { label: 'OCR quality', order: 20 }),
    table('escalate', 'post_rule_validation'),
  ],
  max_consecutive_placements: 3,
};

const renderTab = async (props: Partial<React.ComponentProps<typeof RoutingLayout>> = {}) => {
  const onChange = vi.fn();
  render(
    <IntlProvider locale="en">
      <RoutingLayout
        routing={SECTION}
        onChange={onChange}
        readOnly={false}
        reviewRoutingEnabled
        policyRuleValidationEnabled
        onOpenProcessingSettings={vi.fn()}
        profileName="claims"
        {...props}
      />
    </IntlProvider>,
  );
  if (!props.readOnly) await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
  await act(async () => {});
  return onChange;
};

const wrapper = () => createWrapper(document.body);
// The tab as the page renders it again with the section a change produced.
const cleanupAndRender = (routing: RoutingConfig): void => {
  cleanup();
  render(
    <IntlProvider locale="en">
      <RoutingLayout
        routing={routing}
        onChange={vi.fn()}
        readOnly={false}
        reviewRoutingEnabled
        policyRuleValidationEnabled
        onOpenProcessingSettings={vi.fn()}
        profileName="claims"
      />
    </IntlProvider>,
  );
};
// The widget of each table, in the order shown: the containers whose header is a table's.
const widgets = (): ContainerWrapper[] =>
  wrapper()
    .findAll('[data-testid="routing-table"]')
    .map((element) => element.findContainer()!);
const titles = (): string[] =>
  widgets().map((widget) => widget.findHeader()!.findHeader()!.findHeadingText().getElement().textContent ?? '');
const widget = (title: string): ContainerWrapper => widgets()[titles().indexOf(title)];
const last = (onChange: ReturnType<typeof vi.fn>): RoutingConfig => onChange.mock.calls.at(-1)![0] as RoutingConfig;
const tableIn = (routing: RoutingConfig, id: string): RoutingTable => routing.tables.find((entry) => entry.id === id)!;
const menu = (title: string) => widget(title).findHeader()!.findButtonDropdown()!;
const labelInput = () =>
  wrapper()
    .findAllInputs()
    .find((input) => input.findNativeInput().getElement().getAttribute('aria-label') === 'Table label')!;
const openModals = () =>
  wrapper()
    .findAllModals()
    .filter((modal) => modal.isVisible());

beforeEach(() => {
  listReviewQueues.mockReset().mockResolvedValue([{ id: 'default', name: 'Default', isDefaultQueue: true, enabled: true }]);
  graphql.mockReset();
});

describe('the routing tables', () => {
  it('are listed in the order they run: by stage, then order, with an off table where it would run', async () => {
    await renderTab();

    expect(titles()).toEqual(['OCR quality', 'statement-checks', 'escalate', 'review-routing']);
  });

  it('each say when they run, and a hook-point table its order', async () => {
    await renderTab();
    const runsAfter = (title: string): string => widget(title).findHeader()!.findSelect()!.findTrigger().getElement().textContent ?? '';
    const order = (title: string) => widget(title).findHeader()!.findInput();

    expect(runsAfter('OCR quality')).toBe('OCR');
    expect(runsAfter('escalate')).toBe('Policy rule validation');
    expect(runsAfter('review-routing')).toBe('Review Routing step');
    expect(order('OCR quality')!.getInputValue()).toBe('20');
    expect(order('escalate')!.getInputValue()).toBe('100');
    // The Review Routing step runs one table and ignores order.
    expect(order('review-routing')).toBeNull();
  });

  it('show the placement limit with the table of the Review Routing step only', async () => {
    await renderTab();

    expect(within(widget('review-routing').getElement()).queryByText('Maximum placements in a row')).toBeTruthy();
    expect(within(widget('OCR quality').getElement()).queryByText('Maximum placements in a row')).toBeNull();
  });

  it('offer a test on a document at the Review Routing step only, the table the server tests', async () => {
    await renderTab();

    expect(within(widget('review-routing').getElement()).queryByText('Test on a document')).toBeTruthy();
    expect(within(widget('OCR quality').getElement()).queryByText('Test on a document')).toBeNull();
    expect(within(widget('escalate').getElement()).queryByText('Test on a document')).toBeNull();
  });
});

describe('a section as the configuration API returns it', () => {
  // getConfigVersion answers a stored number as its text: order "20", limit "3".
  const AS_RETURNED = {
    tables: [
      { ...table('review-routing', 'after_policy_rule_validation'), rules: [rule('claims')] },
      { ...table('poor-scans-copy', 'post_ocr'), label: 'Poor scans copy', order: '30' },
      { ...table('poor-scans', 'post_ocr'), label: 'Poor scans', order: '20' },
    ],
    max_consecutive_placements: '3',
  };

  it('shows the order stored as text, and runs the tables by it', async () => {
    await renderTab({ routing: AS_RETURNED });

    expect(titles()).toEqual(['Poor scans', 'Poor scans copy', 'review-routing']);
    expect(widget('Poor scans').findHeader()!.findInput()!.getInputValue()).toBe('20');
    expect(within(widget('review-routing').getElement()).getByDisplayValue('3')).toBeTruthy();
  });

  it('keeps the order, as a number, when another setting of the table changes', async () => {
    const onChange = await renderTab({ routing: AS_RETURNED });

    act(() => widget('Poor scans').findHeader()!.findToggle()!.findNativeInput().click());

    expect(tableIn(last(onChange), 'poor-scans')).toMatchObject({ enabled: false, order: 20 });
    expect(tableIn(last(onChange), 'poor-scans-copy').order).toBe(30);
    expect(last(onChange).max_consecutive_placements).toBe(3);
  });

  it('exports the order to DMN', async () => {
    graphql.mockResolvedValue({ data: { convertRoutingDmn: { xml: '<definitions/>', routing: null } } });
    await renderTab({ routing: AS_RETURNED });

    act(() => menu('Poor scans').openDropdown());
    await act(async () => menu('Poor scans').findItemById('export-1.5')!.click());

    const sent = JSON.parse((graphql.mock.calls.at(-1)![0] as { variables: { content: string } }).variables.content);
    expect(sent.tables).toEqual([expect.objectContaining({ id: 'poor-scans', order: 20 })]);
  });
});

describe('a table moved to another step', () => {
  const MOVABLE: RoutingConfig = {
    ...SECTION,
    tables: [
      table('review-routing', 'after_policy_rule_validation', {
        rules: [
          { ...rule('claims'), conditions: [{ input: 'field_value', path: 'Invoice:Total', aggregate: 'any', test: '> 1000' }] },
          { ...rule('pages'), conditions: [{ input: 'page_count', path: '', aggregate: 'any', test: '> 5' }], actions: [] },
        ],
      }),
    ],
  };

  it('says which of its routing rules cannot run there, and why, as soon as it moves', async () => {
    const onChange = await renderTab({ routing: MOVABLE });
    expect(screen.queryByText('Routing rules that cannot run at this step')).toBeNull();
    const select = widget('review-routing').findHeader()!.findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('post_ocr', { expandToViewport: true }));
    cleanupAndRender(last(onChange));

    const moved = within(widget('review-routing').getElement());
    expect(moved.getByText('Routing rules that cannot run at this step')).toBeTruthy();
    expect(moved.getByText('claims reads Field value, which has no value at this step.')).toBeTruthy();
    expect(moved.getByText('claims has an outcome that a table at this step cannot take.')).toBeTruthy();
    expect(moved.queryByText(/^pages /)).toBeNull();
    const [claims] = widget('review-routing').findContent().findTable()!.findRows();
    expect(within(claims.getElement()).getByText('No value at this step: Field value')).toBeTruthy();
    expect(within(claims.getElement()).getByText('Not available at this step')).toBeTruthy();
  });

  it('leaves the Review Routing step with the built-in routing rules, and the tab says so', async () => {
    await renderTab({ routing: { ...MOVABLE, tables: [{ ...MOVABLE.tables[0], stage: 'post_ocr' }] } });

    expect(screen.getByText('No table runs at the Review Routing step, so that step uses the built-in routing rules.')).toBeTruthy();
  });

  // With only tables that are off there, the step runs no rule at all.
  it.each([true, false])('says nothing of the kind while a table is at the Review Routing step: on %s', async (enabled) => {
    await renderTab({ routing: { ...MOVABLE, tables: [{ ...MOVABLE.tables[0], enabled }] } });

    expect(screen.queryByText(/that step uses the built-in routing rules/)).toBeNull();
  });
});

describe('typing the order of a table', () => {
  // The tab is controlled: the configuration page stores each change and passes it back.
  const Controlled = ({ initial }: { initial: RoutingConfig }): React.JSX.Element => {
    const [routing, setRouting] = React.useState<RoutingConfig>(initial);
    return (
      <IntlProvider locale="en">
        <RoutingLayout
          routing={routing}
          onChange={setRouting}
          readOnly={false}
          reviewRoutingEnabled
          policyRuleValidationEnabled
          onOpenProcessingSettings={vi.fn()}
          profileName="claims"
        />
      </IntlProvider>
    );
  };
  const TWO_AFTER_OCR: RoutingConfig = {
    ...SECTION,
    tables: [
      table('review-routing', 'after_policy_rule_validation'),
      table('first', 'post_ocr', { order: 20 }),
      table('second', 'post_ocr', { order: 30 }),
    ],
  };

  it('keeps the tables where they are while the field has the focus, and runs them by the new order after', async () => {
    render(<Controlled initial={TWO_AFTER_OCR} />);
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalled());
    const field = widget('first').findHeader()!.findInput()!;
    const native = field.findNativeInput().getElement();

    act(() => native.focus());
    act(() => field.setInputValue('4'));
    act(() => field.setInputValue('40'));
    expect(titles()).toEqual(['first', 'second', 'review-routing']);
    expect(document.activeElement).toBe(native);

    act(() => native.blur());
    expect(titles()).toEqual(['second', 'first', 'review-routing']);
    expect(widget('first').findHeader()!.findInput()!.getInputValue()).toBe('40');
  });
});

describe('a table after extraction', () => {
  const AFTER_SECTIONS: RoutingConfig = {
    ...SECTION,
    tables: [...SECTION.tables, table('sections', 'post_extraction', { order: 5 })],
  };

  it('runs between Classification and Policy rule validation, says so, and has no order', async () => {
    await renderTab({ routing: AFTER_SECTIONS });

    expect(titles()).toEqual(['OCR quality', 'statement-checks', 'sections', 'escalate', 'review-routing']);
    const header = widget('sections').findHeader()!;
    expect(header.findSelect()!.findTrigger().getElement().textContent).toBe('Extraction (after all sections)');
    expect(header.findInput()).toBeNull();
  });

  it('is not reached in Blueprint mode', async () => {
    await renderTab({ routing: AFTER_SECTIONS, blueprintMode: true });

    expect(within(widget('sections').getElement()).getByText(/which does not reach Extraction \(after all sections\)/)).toBeTruthy();
  });
});

describe('the outcome column', () => {
  const OUTCOMES: RoutingConfig = {
    ...SECTION,
    tables: [
      table('escalate', 'post_rule_validation', {
        rules: [
          { ...rule('again'), actions: [{ type: 'run_from', start_at: 'extraction', profile: 'plain-text' }] },
          { ...rule('cheaper'), actions: [{ type: 'override', overrides: { 'summarization.enabled': false } }] },
          { ...rule('nothing'), actions: [] },
        ],
      }),
      table('review-routing', 'after_policy_rule_validation', { rules: [rule('to-queue')] }),
    ],
  };
  const outcomes = (title: string): { icon: string | null; text: string }[] =>
    widget(title)
      .findContent()
      .findTable()!
      .findRows()
      .map((row) => {
        const cell = row.getElement().querySelectorAll('td')[5];
        return {
          icon: cell.querySelector('[role="img"]')?.getAttribute('aria-label') ?? null,
          text: cell.textContent ?? '',
        };
      });

  it('marks the kind of outcome before its text, with a name for assistive technology', async () => {
    await renderTab({ routing: OUTCOMES });

    expect(outcomes('escalate')).toEqual([
      { icon: 'Processed again', text: 'Run again from Extraction under plain-text' },
      { icon: 'Settings changed', text: 'Override summarization.enabled' },
      { icon: 'No action', text: 'No action' },
    ]);
    expect(outcomes('review-routing')).toEqual([{ icon: 'Human review', text: 'Review queue: Default' }]);
    expect(
      widget('escalate').findContent().findTable()!.findRows()[0].getElement().querySelector('[data-testid="outcome-icon-run_from"]'),
    ).toBeTruthy();
  });

  it('puts the same marks on the outcome choice, hidden from assistive technology beside its text', async () => {
    await renderTab({ routing: OUTCOMES });
    const choice = widget('review-routing').findContent().findRadioGroup()!;

    expect(
      choice
        .findButtons()
        .map((button) => button.findLabel().getElement().querySelector('[data-testid^="outcome-icon-"]')?.getAttribute('data-testid')),
    ).toEqual(['outcome-icon-no_review', 'outcome-icon-queue', 'outcome-icon-run_from']);
    expect(within(choice.getElement()).getByRole('radio', { name: 'Send to a review queue' })).toBeTruthy();
  });
});

describe('the header of a table', () => {
  it('moves the table to another stage', async () => {
    const onChange = await renderTab();
    const select = widget('escalate').findHeader()!.findSelect()!;

    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('post_ocr', { expandToViewport: true }));

    expect(tableIn(last(onChange), 'escalate')).toMatchObject({ stage: 'post_ocr' });
    expect(last(onChange).tables).toHaveLength(4);
  });

  it('changes the order only to a whole number', async () => {
    const onChange = await renderTab();
    const input = widget('OCR quality').findHeader()!.findInput()!;

    act(() => input.setInputValue('2.5'));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText('Enter a whole number. Lower runs first.')).toBeTruthy();
    act(() => input.setInputValue('5'));
    expect(tableIn(last(onChange), 'ocr-quality')).toMatchObject({ order: 5 });
  });

  it('turns the table off and on', async () => {
    const onChange = await renderTab();

    act(() => widget('escalate').findHeader()!.findToggle()!.findNativeInput().click());
    expect(tableIn(last(onChange), 'escalate')).toMatchObject({ enabled: false });
    act(() => widget('statement-checks').findHeader()!.findToggle()!.findNativeInput().click());
    expect(tableIn(last(onChange), 'statement-checks')).toMatchObject({ enabled: true });
  });

  it('refuses a label longer than the server takes', async () => {
    const onChange = await renderTab();
    const element = widget('escalate').getElement();
    const escalate = () => within(element);

    fireEvent.click(escalate().getByLabelText('Edit the label of escalate'));
    act(() => labelInput().setInputValue('é'.repeat(101)));

    expect(escalate().getByText('Use at most 200 bytes.')).toBeTruthy();
    expect((escalate().getByText('Save').closest('button') as HTMLButtonElement).disabled).toBe(true);
    act(() => labelInput().findNativeInput().keydown({ key: 'Enter' }));
    expect(onChange).not.toHaveBeenCalled();
    act(() => labelInput().setInputValue('é'.repeat(100)));
    fireEvent.click(escalate().getByText('Save'));
    expect(tableIn(last(onChange), 'escalate').label).toBe('é'.repeat(100));
  });

  // One table and lookups in its widget: a role query over the whole tab took over a second
  // in CI, and editing a label needs two.
  const editLabel = (title: string, value: string): void => {
    fireEvent.click(document.querySelector(`button[aria-label="Edit the label of ${title}"]`)!);
    act(() => labelInput().setInputValue(value));
    fireEvent.click(within(widgets()[0].getElement()).getByText('Save'));
  };
  const withOnly = (id: string) => renderTab({ routing: { ...SECTION, tables: [tableIn(SECTION, id)] } });

  it('edits the label, without the spaces around it', async () => {
    const onChange = await withOnly('escalate');

    editLabel('escalate', '  Escalate  ');

    expect(tableIn(last(onChange), 'escalate').label).toBe('Escalate');
  });

  it('drops the label when it is emptied', async () => {
    const onChange = await withOnly('ocr-quality');

    editLabel('OCR quality', '');

    expect(Object.keys(tableIn(last(onChange), 'ocr-quality'))).not.toContain('label');
  });

  it('offers the DMN import and exports and the deleting of the table; restoring built-in rules at the Review Routing step only', async () => {
    await renderTab();
    const items = (title: string): string[] => {
      act(() => menu(title).openDropdown());
      const found = menu(title)
        .findItems()
        .map((item) => item.getElement().getAttribute('data-testid') ?? '');
      // A second click closes the menu.
      act(() => menu(title).openDropdown());
      return found;
    };

    expect(items('review-routing')).toEqual(['import', 'export-1.5', 'export-1.3', 'restore', 'delete-table']);
    expect(items('OCR quality')).toEqual(['import', 'export-1.5', 'export-1.3', 'delete-table']);
  });

  it('adds a routing rule with no action at a hook point', async () => {
    const onChange = await renderTab();

    fireEvent.click(within(widget('OCR quality').getElement()).getByRole('button', { name: 'Add routing rule to OCR quality' }));
    const [modal] = openModals();
    act(() => {
      fireEvent.change(modal.findContent().findAll('input')[0].getElement(), { target: { value: 'poor-read' } });
    });
    fireEvent.click(within(modal.getElement()).getByRole('button', { name: 'Save routing rule' }));

    expect(tableIn(last(onChange), 'ocr-quality').rules).toEqual([
      { id: 'poor-read', label: '', enabled: true, conditions: [], actions: [], reason: '' },
    ]);
  });
});

describe('testing a table that is off', () => {
  it('tests it as if it were on, and says so', async () => {
    graphql.mockResolvedValue({
      data: {
        testRoutingTable: { decision: 'continue', matchedRuleId: null, outcomeKind: 'no_review', inputs: '{}', staleReferences: [] },
      },
    });
    const off: RoutingConfig = {
      ...SECTION,
      tables: [table('review-routing', 'after_policy_rule_validation', { enabled: false, rules: [rule('claims')] })],
    };
    await renderTab({ routing: off });
    const panel = widget('review-routing').findContent().findExpandableSection()!;
    act(() => panel.findExpandButton().click());

    expect(within(panel.getElement()).getByText('This table is off. The test runs it as if it were on.')).toBeTruthy();
    act(() => panel.findContent().findInput()!.setInputValue('batch-1/invoice.pdf'));
    await act(async () => {
      fireEvent.click(within(panel.getElement()).getByRole('button', { name: 'Test' }));
    });

    const sent = JSON.parse((graphql.mock.calls.at(-1)![0] as { variables: { routing: string } }).variables.routing);
    expect(sent.tables).toEqual([expect.objectContaining({ id: 'review-routing', enabled: true, rules: [rule('claims')] })]);
  });

  it('says nothing of the kind for a table that is on', async () => {
    await renderTab();
    const panel = widget('review-routing').findContent().findExpandableSection()!;
    act(() => panel.findExpandButton().click());

    expect(within(panel.getElement()).queryByText(/This table is off/)).toBeNull();
  });
});

describe('a condition on a yes or no input', () => {
  it('reads Yes or No, and Present or Missing for a class, in place of true and false', async () => {
    const yesOrNo: RoutingConfig = {
      ...SECTION,
      tables: [
        table('review-routing', 'after_policy_rule_validation', {
          rules: [
            {
              ...rule('unreviewed'),
              conditions: [
                { input: 'reviewed', path: '', aggregate: 'any', test: 'false' },
                { input: 'class_present', path: 'Invoice', aggregate: 'any', test: 'true' },
              ],
            },
          ],
        }),
      ],
    };
    await renderTab({ routing: yesOrNo });
    const [row] = widget('review-routing').findContent().findTable()!.findRows();
    const conditions = row.getElement().querySelectorAll('td')[4].textContent;

    expect(conditions).toBe('Reviewed: No and Class is present Invoice: Present');
  });
});

describe('a table read by another role', () => {
  it('shows its order as text, and its switch read-only like the switch of a routing rule', async () => {
    await renderTab({ readOnly: true });
    const header = widget('OCR quality').findHeader()!;

    expect(header.findInput()).toBeNull();
    expect(within(header.getElement()).getByText('20')).toBeTruthy();
    expect(header.findToggle()!.findNativeInput().getElement().getAttribute('aria-disabled')).toBe('true');
    const [ruleRow] = widget('review-routing').findContent().findTable()!.findRows();
    const ruleSwitch = ruleRow.findToggle()!.findNativeInput().getElement();
    expect([ruleSwitch.getAttribute('aria-disabled'), ruleSwitch.disabled]).toEqual(['true', false]);
  });
});

describe('the buttons of each table', () => {
  it('name the table they act on, so that each has its own name', async () => {
    await renderTab();

    expect(screen.getByRole('button', { name: 'Add routing rule to OCR quality' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Add routing rule to escalate' })).toBeTruthy();
    expect(menu('OCR quality').findNativeButton().getElement().getAttribute('aria-label')).toBe('More actions for OCR quality');
  });

  it('name the close button of the dialogs they open', async () => {
    await renderTab();

    fireEvent.click(screen.getByRole('button', { name: 'Add routing rule to escalate' }));
    expect(within(openModals()[0].getElement()).getByRole('button', { name: 'Close dialog' })).toBeTruthy();
    fireEvent.click(within(openModals()[0].getElement()).getByRole('button', { name: 'Cancel' }));
    act(() => menu('escalate').openDropdown());
    act(() => menu('escalate').findItemById('delete-table')!.click());
    expect(within(openModals()[0].getElement()).getByRole('button', { name: 'Close dialog' })).toBeTruthy();
  });
});

describe('adding and deleting a table', () => {
  it('adds an empty table after policy rule validation', async () => {
    const onChange = await renderTab();

    fireEvent.click(screen.getByRole('button', { name: 'Add routing table' }));

    expect(last(onChange).tables.at(-1)).toMatchObject({ id: 'routing-table-5', stage: 'post_rule_validation', enabled: true });
  });

  it.each([[{ tables: [] }], [undefined]])(
    'shows that %j runs the built-in routing rules, and adds only the table asked for',
    async (routing) => {
      const onChange = await renderTab({ routing });

      expect(widgets()).toHaveLength(0);
      expect(screen.getByText(/so that step uses the built-in routing rules/)).toBeTruthy();
      expect(onChange).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole('button', { name: 'Add routing table' }));

      // No table at the Review Routing step, where an empty one would switch the built-in rules off.
      expect(last(onChange).tables.map(({ id, stage }) => [id, stage])).toEqual([['routing-table-1', 'post_rule_validation']]);
    },
  );

  it('deletes a table once the deletion is confirmed', async () => {
    const onChange = await renderTab();

    act(() => menu('escalate').openDropdown());
    act(() => menu('escalate').findItemById('delete-table')!.click());
    const [confirmation] = openModals();
    expect(confirmation.findHeader().getElement().textContent).toBe('Delete routing table escalate?');
    fireEvent.click(within(confirmation.getElement()).getByRole('button', { name: 'Delete' }));

    expect(last(onChange).tables.map((entry) => entry.id)).toEqual(['review-routing', 'statement-checks', 'ocr-quality']);
  });

  it('keeps the only table of a profile', async () => {
    await renderTab({ routing: { ...SECTION, tables: [SECTION.tables[0]] } });

    act(() => menu('review-routing').openDropdown());
    const item = menu('review-routing').findItemById('delete-table')!.getElement();
    expect(item.matches('[aria-disabled="true"]') || item.querySelector('[aria-disabled="true"]') !== null).toBe(true);
  });
});

describe('what is wrong with where a table runs', () => {
  it('is a second table on at the Review Routing step', async () => {
    await renderTab({
      routing: { ...SECTION, tables: [...SECTION.tables, table('second-review', 'after_policy_rule_validation')] },
    });

    expect(within(widget('second-review').getElement()).getByText(/The Review Routing step runs one table/)).toBeTruthy();
    expect(within(widget('review-routing').getElement()).queryByText(/The Review Routing step runs one table/)).toBeNull();
  });

  it('is a table after OCR in Blueprint mode', async () => {
    await renderTab({ blueprintMode: true });

    expect(within(widget('OCR quality').getElement()).getByText(/which does not reach OCR/)).toBeTruthy();
    expect(within(widget('escalate').getElement()).queryByText(/Blueprint mode/)).toBeNull();
  });

  it('is a table after classification in Blueprint mode that is off, which the server refuses as well', async () => {
    await renderTab({ blueprintMode: true });

    expect(
      within(widget('statement-checks').getElement()).getByText(
        'This profile uses Blueprint mode, which does not reach Classification. The configuration cannot be saved while a table runs there, on or off. Choose Policy rule validation or the Review Routing step.',
      ),
    ).toBeTruthy();
  });
});

describe('what the server refused', () => {
  it('shows on the table it names', async () => {
    const refusal = "Routing table 'ocr-quality', rule 'r': the action type 'run_from' is not supported";
    await renderTab({ serverError: refusal });

    expect(within(widget('OCR quality').getElement()).getByText(refusal)).toBeTruthy();
    expect(within(widget('review-routing').getElement()).queryByText(refusal)).toBeNull();
  });

  it('shows above the tables when it is about the section', async () => {
    const refusal = 'The routing section must hold exactly one table; it holds 4';
    await renderTab({ serverError: refusal });

    expect(screen.getByText('The configuration was not saved: the routing section was refused')).toBeTruthy();
    expect(widgets().some((entry) => within(entry.getElement()).queryByText(refusal))).toBe(false);
  });
});

describe('importing a DMN file into one table', () => {
  const importInto = async (from: string | undefined): Promise<RoutingTable> => {
    const read = { ...table('from-file', 'after_policy_rule_validation'), engine: from };
    graphql.mockResolvedValue({ data: { convertRoutingDmn: { routing: JSON.stringify({ tables: [read] }), xml: null } } });
    const onChange = await renderTab({ routing: { ...SECTION, tables: [table('scored', 'post_ocr', { engine: 'kie' })] } });
    const input = within(widget('scored').getElement()).getByLabelText('DMN file to import') as HTMLInputElement;
    await act(async () => {
      fireEvent.change(input, { target: { files: [new File(['<definitions/>'], 'scored.dmn', { type: 'application/xml' })] } });
    });
    fireEvent.click(within(openModals()[0].getElement()).getByRole('button', { name: 'Replace' }));
    return tableIn(last(onChange), 'scored');
  };

  it('takes the engine the file names', async () => {
    expect((await importInto('builtin')).engine).toBe('builtin');
  });

  it('keeps the engine of the table when the file names none', async () => {
    expect((await importInto(undefined)).engine).toBe('kie');
  });

  it('replaces that table’s routing rules and keeps where it runs', async () => {
    const imported = {
      tables: [{ id: 'from-file', stage: 'after_policy_rule_validation', rules: [rule('imported')], default_outcome: { actions: [] } }],
    };
    graphql.mockResolvedValue({ data: { convertRoutingDmn: { routing: JSON.stringify(imported), xml: null } } });
    const onChange = await renderTab();

    act(() => menu('OCR quality').openDropdown());
    act(() => menu('OCR quality').findItemById('import')!.click());
    const input = within(widget('OCR quality').getElement()).getByLabelText('DMN file to import') as HTMLInputElement;
    const file = new File(['<definitions/>'], 'quality.dmn', { type: 'application/xml' });
    await act(async () => {
      fireEvent.change(input, { target: { files: [file] } });
    });
    fireEvent.click(within(openModals()[0].getElement()).getByRole('button', { name: 'Replace' }));

    expect(tableIn(last(onChange), 'ocr-quality')).toMatchObject({
      id: 'ocr-quality',
      stage: 'post_ocr',
      order: 20,
      rules: [rule('imported')],
    });
    expect(last(onChange).tables.map((entry) => entry.id)).toEqual(['review-routing', 'statement-checks', 'ocr-quality', 'escalate']);
  });
});
