// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Routing tables in a step's post-step hook list, in Processing Settings: listed beside
 * the Lambda hooks in run order, opened in the Routing Rules tab, removed from the step,
 * and added through Add hook. The hook list and the Routing Rules tab edit the same
 * `stage`, `order` and `enabled` of a table in the form.
 */
import React, { useState } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));
const role = vi.hoisted(() => ({ isAdmin: true, canWrite: true, loading: false }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
const listReviewQueues = vi.fn();
vi.mock('../../review-queues/reviewer-assignment', () => ({ listReviewQueues: () => listReviewQueues() }));

import ConfigBuilder from '../ConfigBuilder';
import type { RoutingConfig, RoutingTable } from '../../config-routing/routing-types';

const hookList = (sectionLabel: string, order: number) => ({
  type: 'object',
  sectionLabel,
  properties: {
    postHook: {
      type: 'array',
      listLabel: 'Post-step pipeline hooks',
      itemLabel: 'Hook',
      items: {
        type: 'object',
        properties: {
          featureId: { type: 'string', order: 0 },
          arn: { type: 'string', order: 1 },
          order: { type: 'number', order: 2 },
        },
      },
    },
  },
  order,
});
const SCHEMA = {
  type: 'object',
  properties: { ocr: hookList('OCR', 1), extraction: hookList('Extraction', 2), summarization: hookList('Summarization', 3) },
};
const FORM = {
  ocr: {
    postHook: [
      { featureId: 'audit', arn: 'arn:aws:lambda:us-east-1:111122223333:function:GENAIIDP-audit', order: 200 },
      { featureId: 'ocr-scorer', arn: 'arn:aws:lambda:us-east-1:111122223333:function:GENAIIDP-scorer', order: 10 },
    ],
  },
  extraction: {
    postHook: [{ featureId: 'redactor', arn: 'arn:aws:lambda:us-east-1:111122223333:function:GENAIIDP-redactor', order: 500 }],
  },
  summarization: { postHook: [] },
};
const table = (id: string, stage: string, extra: Partial<RoutingTable> = {}): RoutingTable => ({
  id,
  stage,
  hit_policy: 'FIRST',
  engine: 'builtin',
  rules: [],
  default_outcome: { actions: [], reason: '' },
  ...extra,
});
const ROUTING: RoutingConfig = {
  tables: [
    table('review-routing', 'after_policy_rule_validation'),
    table('ocr-quality', 'post_ocr', { label: 'OCR quality', order: 50 }),
    table('escalate', 'post_rule_validation'),
    table('section-checks', 'post_extraction', { label: 'Section checks', order: 1 }),
  ],
  max_consecutive_placements: 3,
};

/** The page around the editor: it keeps the routing section and the tab, as ConfigurationLayout does. */
const Page = ({
  onRoutingChange,
  readOnly = false,
  initial = ROUTING,
}: {
  onRoutingChange: (routing: RoutingConfig) => void;
  readOnly?: boolean;
  initial?: RoutingConfig;
}) => {
  const [routing, setRouting] = useState<RoutingConfig>(initial);
  const [tab, setTab] = useState('configuration');
  return (
    <IntlProvider locale="en">
      <MemoryRouter>
        <ConfigBuilder
          schema={SCHEMA}
          formValues={FORM}
          onChange={vi.fn()}
          showRoutingTab
          routing={routing}
          routingReadOnly={readOnly}
          onRoutingChange={(next) => {
            onRoutingChange(next);
            setRouting(next);
          }}
          activeTabId={tab}
          onTabChange={setTab}
        />
      </MemoryRouter>
    </IntlProvider>
  );
};

const renderPage = (readOnly = false, initial = ROUTING) => {
  const onRoutingChange = vi.fn();
  render(<Page onRoutingChange={onRoutingChange} readOnly={readOnly} initial={initial} />);
  return onRoutingChange;
};
const wrapper = () => createWrapper(document.body);
const expandList = (index = 0): void => {
  fireEvent.click(screen.getAllByRole('button', { name: 'Expand list' })[index]);
};
const ocrSection = () => wrapper().findAllContainers()[0].getElement();
/** What the OCR hook list shows, in order: a Lambda hook by its ARN field, a table by its label. */
const listed = (): string[] => {
  // In document order: a selector list is not answered in document order by every DOM.
  const entries = [...ocrSection().querySelectorAll('*')].filter((element) =>
    element.matches('input[value^="arn:"], [data-testid="routing-table-hook"]'),
  );
  return entries.map((entry) =>
    entry.matches('[data-testid="routing-table-hook"]')
      ? `table:${entry.querySelector('[class*="font-weight-bold"]')?.textContent}`
      : `lambda:${(entry as HTMLInputElement).value.split('GENAIIDP-')[1]}`,
  );
};
const last = (onRoutingChange: ReturnType<typeof vi.fn>): RoutingConfig => onRoutingChange.mock.calls.at(-1)![0] as RoutingConfig;
const tableIn = (routing: RoutingConfig, id: string): RoutingTable => routing.tables.find((entry) => entry.id === id)!;
const addHookMenu = () =>
  wrapper()
    .findAllButtonDropdowns()
    .find((menu) => menu.getElement().textContent?.includes('Add hook'))!;

beforeEach(() => {
  role.isAdmin = true;
  listReviewQueues.mockReset().mockResolvedValue([{ id: 'default', name: 'Default', isDefaultQueue: true, enabled: true }]);
});

describe("a step's hook list", () => {
  it('lists the routing tables of its stage beside the Lambda hooks, in run order', () => {
    renderPage();
    expandList();

    expect(listed()).toEqual(['lambda:scorer', 'table:OCR quality', 'lambda:audit']);
    expect(screen.getByText('Post-step pipeline hooks (3)')).toBeTruthy();
    const row = within(ocrSection()).getByTestId('routing-table-hook');
    expect(within(row).getByText('Routing table')).toBeTruthy();
    expect(within(row).getByText('Order 50')).toBeTruthy();
  });

  it('holds no routing table in a step that is not a hook point for tables', () => {
    renderPage();
    expandList(2);

    expect(screen.queryAllByTestId('routing-table-hook')).toHaveLength(0);
    expect(within(wrapper().findAllContainers()[2].getElement()).getByRole('button', { name: 'Add Hook' })).toBeTruthy();
  });

  it('lists a table after extraction below the Lambda hooks, with no order and a note that it runs once', () => {
    renderPage();
    expandList(1);
    const section = wrapper().findAllContainers()[1].getElement();
    const order = [...section.querySelectorAll('*')]
      .filter((element) => element.matches('input[value^="arn:"], [data-testid="routing-table-hook"]'))
      .map((element) => (element.matches('input') ? 'lambda' : 'table'));
    const row = within(section).getByTestId('routing-table-hook');

    // The Lambda hook's order is 500 and the table's 1: the table still comes after it.
    expect(order).toEqual(['lambda', 'table']);
    expect(within(row).getByText('Section checks')).toBeTruthy();
    expect(within(row).queryByText(/^Order /)).toBeNull();
    expect(within(row).getByText(/Runs once per document, after the sections are extracted/)).toBeTruthy();
    expect(within(row).getByText(/The Lambda hooks above run per section/)).toBeTruthy();
  });

  it('adds a table after extraction with no order', () => {
    const onRoutingChange = renderPage();
    expandList(1);
    const menu = createWrapper(wrapper().findAllContainers()[1].getElement())
      .findAllButtonDropdowns()
      .find((candidate) => candidate.getElement().textContent?.includes('Add hook'))!;

    act(() => menu.openDropdown());
    act(() => menu.findItemById('table')!.click());
    const modal = wrapper()
      .findAllModals()
      .find((candidate) => candidate.isVisible())!;
    expect(modal.findContent().findInput()).toBeNull();
    const select = modal.findContent().findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('1'));
    fireEvent.click(within(modal.getElement()).getByRole('button', { name: 'Add' }));

    expect(tableIn(last(onRoutingChange), 'ocr-quality')).toMatchObject({ stage: 'post_extraction', order: 50, enabled: true });
  });

  it('opens a table in the Routing Rules tab', async () => {
    renderPage();
    expandList();

    fireEvent.click(screen.getByRole('button', { name: 'Open OCR quality in Routing Rules' }));

    await waitFor(() => expect(wrapper().findTabs()!.findActiveTab()!.getElement().textContent).toBe('Routing Rules'));
    const titles = screen
      .getAllByTestId('routing-table')
      .map((element) => createWrapper(element).findContainer()!.findHeader()!.findHeader()!.findHeadingText().getElement().textContent);
    expect(titles).toContain('OCR quality');
  });

  it('removes a table from the step by turning it off', () => {
    const onRoutingChange = renderPage();
    expandList();

    fireEvent.click(screen.getByRole('button', { name: 'Remove OCR quality from this step' }));

    expect(tableIn(last(onRoutingChange), 'ocr-quality')).toMatchObject({ stage: 'post_ocr', order: 50, enabled: false });
    expect(listed()).toEqual(['lambda:scorer', 'lambda:audit']);
  });

  it('adds a routing table with an order through Add hook, which sets its stage and order', () => {
    const onRoutingChange = renderPage();
    expandList();

    act(() => addHookMenu().openDropdown());
    act(() => addHookMenu().findItemById('table')!.click());
    const modal = wrapper()
      .findAllModals()
      .find((candidate) => candidate.isVisible())!;
    const select = modal.findContent().findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('2'));
    act(() => modal.findContent().findInput()!.setInputValue('5'));
    fireEvent.click(within(modal.getElement()).getByRole('button', { name: 'Add' }));

    expect(tableIn(last(onRoutingChange), 'escalate')).toMatchObject({ stage: 'post_ocr', order: 5, enabled: true });
    expect(listed()).toEqual(['table:escalate', 'lambda:scorer', 'table:OCR quality', 'lambda:audit']);
  });

  it('still adds a Lambda function through Add hook', () => {
    renderPage();
    expandList();

    act(() => addHookMenu().openDropdown());
    act(() => addHookMenu().findItemById('lambda')!.click());

    expect(screen.getByText('Add new Hook')).toBeTruthy();
  });

  it('offers no routing table change to a user who cannot change routing tables', () => {
    renderPage(true);
    expandList();

    expect(screen.queryByRole('button', { name: 'Remove OCR quality from this step' })).toBeNull();
    act(() => addHookMenu().openDropdown());
    const item = addHookMenu().findItemById('table')!.getElement();
    expect(item.matches('[aria-disabled="true"]') || item.querySelector('[aria-disabled="true"]') !== null).toBe(true);
  });
});

describe('Add hook on a hook list that cannot be changed', () => {
  const adminOnlySchema = {
    ...SCHEMA,
    properties: {
      ...SCHEMA.properties,
      ocr: { ...SCHEMA.properties.ocr, properties: { postHook: { ...SCHEMA.properties.ocr.properties.postHook, adminOnly: true } } },
    },
  };
  const renderBuilder = (props: { readOnly?: boolean; schema?: Record<string, unknown> }): void => {
    render(
      <IntlProvider locale="en">
        <MemoryRouter>
          <ConfigBuilder schema={SCHEMA} formValues={FORM} onChange={vi.fn()} showRoutingTab routing={ROUTING} {...props} />
        </MemoryRouter>
      </IntlProvider>,
    );
    expandList();
  };

  it('is enabled on a list the user can change', () => {
    renderBuilder({});
    expect(addHookMenu().findNativeButton().getElement().disabled).toBe(false);
  });

  it('is disabled on a profile that cannot be saved', () => {
    renderBuilder({ readOnly: true });
    expect(addHookMenu().findNativeButton().getElement().disabled).toBe(true);
  });

  it('is disabled for a user who is not an Admin on a list only Admins can change', () => {
    role.isAdmin = false;
    renderBuilder({ schema: adminOnlySchema });
    expect(addHookMenu().findNativeButton().getElement().disabled).toBe(true);
  });
});

describe('the hook list and the Routing Rules tab', () => {
  it('edit the same stage and order of a table', async () => {
    const onRoutingChange = renderPage();

    // On the tab: move escalate to OCR, at order 30.
    act(() => wrapper().findTabs()!.findTabLinkById('routing')!.click());
    await act(async () => {});
    const escalate = screen
      .getAllByTestId('routing-table')
      .map((element) => createWrapper(element).findContainer()!)
      .find((container) => container.findHeader()!.findHeader()!.findHeadingText().getElement().textContent === 'escalate')!;
    const runsAfter = escalate.findHeader()!.findSelect()!;
    act(() => runsAfter.openDropdown());
    act(() => runsAfter.selectOptionByValue('post_ocr', { expandToViewport: true }));
    act(() => escalate.findHeader()!.findInput()!.setInputValue('30'));
    expect(tableIn(last(onRoutingChange), 'escalate')).toMatchObject({ stage: 'post_ocr', order: 30 });
    const titles = (): (string | null)[] =>
      screen
        .getAllByTestId('routing-table')
        .map((element) => createWrapper(element).findContainer()!.findHeader()!.findHeader()!.findHeadingText().getElement().textContent);
    const onTheTab = titles();

    // In Processing Settings, the OCR hook list shows it at that place.
    act(() => wrapper().findTabs()!.findTabLinkById('configuration')!.click());
    expandList();
    expect(listed()).toEqual(['lambda:scorer', 'table:escalate', 'table:OCR quality', 'lambda:audit']);

    // Removed there, it shows as off on the tab, still after OCR and in the same place.
    // Found by its name in the markup: the Routing Rules tab stays mounted once shown, and
    // a role query across both tabs is slow on a loaded machine.
    fireEvent.click(document.querySelector('[aria-label="Remove escalate from this step"]')!);
    act(() => wrapper().findTabs()!.findTabLinkById('routing')!.click());
    await act(async () => {});
    expect(titles()).toEqual(onTheTab);
    expect(tableIn(last(onRoutingChange), 'escalate')).toMatchObject({ stage: 'post_ocr', order: 30, enabled: false });
  });
});

describe('the dialog that adds a routing table to a step', () => {
  const openAddTable = () => {
    act(() => addHookMenu().openDropdown());
    act(() => addHookMenu().findItemById('table')!.click());
    return wrapper()
      .findAllModals()
      .find((candidate) => candidate.isVisible())!;
  };
  const choose = (modal: ReturnType<typeof openAddTable>, index: number) => {
    const select = modal.findContent().findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue(String(index)));
  };

  it('opens with no table chosen, since a choice moves the table from where it runs', () => {
    renderPage();
    expandList();

    const modal = openAddTable();

    expect(modal.findContent().findSelect()!.findTrigger().getElement().textContent).toBe('Choose a table');
    expect(within(modal.getElement()).getByRole<HTMLButtonElement>('button', { name: 'Add' }).disabled).toBe(true);
  });

  it("starts the order at the chosen table's own, so a table taken out and added back runs where it ran", () => {
    const onRoutingChange = renderPage();
    expandList();
    fireEvent.click(screen.getByRole('button', { name: 'Remove OCR quality from this step' }));

    const modal = openAddTable();
    choose(modal, 1);
    expect(modal.findContent().findInput()!.getInputValue()).toBe('50');
    fireEvent.click(within(modal.getElement()).getByRole('button', { name: 'Add' }));

    expect(tableIn(last(onRoutingChange), 'ocr-quality')).toMatchObject({ stage: 'post_ocr', order: 50, enabled: true });
    expect(listed()).toEqual(['lambda:scorer', 'table:OCR quality', 'lambda:audit']);
  });

  it('warns that the rules of the chosen table cannot run at the step, and that the Review Routing step then has no table', () => {
    const queueRule = {
      id: 'claims',
      label: '',
      enabled: true,
      conditions: [{ input: 'field_value', path: 'Invoice:Total', aggregate: 'any', test: '> 1000' }],
      actions: [{ type: 'review_queue', queue: 'claims' }],
      reason: '',
    };
    renderPage(false, { ...ROUTING, tables: [{ ...ROUTING.tables[0], rules: [queueRule] }, ...ROUTING.tables.slice(1)] });
    expandList();

    const modal = openAddTable();
    choose(modal, 0);

    expect(within(modal.getElement()).getByText(/1 routing rule of this table cannot run at this step/)).toBeTruthy();
    expect(within(modal.getElement()).getByText(/which then uses the built-in routing rules/)).toBeTruthy();
    choose(modal, 2);
    expect(within(modal.getElement()).queryByText(/cannot run at this step/)).toBeNull();
    expect(within(modal.getElement()).queryByText(/built-in routing rules/)).toBeNull();
  });

  it('names its close button', () => {
    renderPage();
    expandList();

    const modal = openAddTable();

    expect(within(modal.getElement()).getByRole('button', { name: 'Close dialog' })).toBeTruthy();
  });
});

describe('a change of tab while the Routing Rules tab holds edits not yet in the form', () => {
  const tabTo = (id: string): void => {
    act(() => wrapper().findTabs()!.findTabLinkById(id)!.click());
  };
  const visibleModal = () =>
    wrapper()
      .findAllModals()
      .find((candidate) => candidate.isVisible());
  const openRuleDialog = async (): Promise<void> => {
    renderPage();
    tabTo('routing');
    await act(async () => {});
    fireEvent.click(document.querySelector('[aria-label="Add routing rule to escalate"]')!);
    expect(visibleModal()).toBeTruthy();
  };

  it('hides an open routing rule dialog with its tab, and shows it again with what was typed in it', async () => {
    await openRuleDialog();
    act(() => {
      fireEvent.change(visibleModal()!.findContent().findAll('input')[0].getElement(), { target: { value: 'kept-draft' } });
    });

    // A tab changes under the dialog when the page's URL does, as browser Back does.
    tabTo('configuration');
    expect(visibleModal()).toBeUndefined();
    tabTo('routing');

    expect(visibleModal()).toBeTruthy();
    expect((visibleModal()!.findContent().findAll('input')[0].getElement() as HTMLInputElement).value).toBe('kept-draft');
  });

  it('closes a routing rule dialog that holds no change, which does not come back with its tab', async () => {
    await openRuleDialog();

    tabTo('configuration');
    expect(visibleModal()).toBeUndefined();
    tabTo('routing');

    expect(visibleModal()).toBeUndefined();
  });

  it('cancels a confirmation open on the tab', async () => {
    renderPage();
    tabTo('routing');
    await act(async () => {});
    const menu = wrapper()
      .findAllButtonDropdowns()
      .find((candidate) => candidate.findNativeButton().getElement().getAttribute('aria-label') === 'More actions for escalate')!;
    act(() => menu.openDropdown());
    act(() => menu.findItemById('delete-table')!.click());
    expect(visibleModal()!.findHeader().getElement().textContent).toBe('Delete routing table escalate?');

    tabTo('configuration');
    expect(visibleModal()).toBeUndefined();
    tabTo('routing');

    expect(visibleModal()).toBeUndefined();
  });

  it('keeps a table label being edited', async () => {
    renderPage();
    tabTo('routing');
    await act(async () => {});
    const labelField = (): HTMLInputElement => document.querySelector('input[aria-label="Table label"]')!;
    fireEvent.click(document.querySelector('[aria-label="Edit the label of escalate"]')!);
    act(() => {
      fireEvent.change(labelField(), { target: { value: 'Escalate on low confidence' } });
    });

    tabTo('configuration');
    tabTo('routing');

    expect(labelField().value).toBe('Escalate on low confidence');
  });
});
