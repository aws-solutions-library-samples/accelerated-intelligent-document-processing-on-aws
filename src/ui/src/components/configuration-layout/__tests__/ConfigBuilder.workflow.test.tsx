// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Workflow tab of the configuration editor comes first, and is where the editor
 * opens, when the page asks for it. Clicking a step shows Processing Settings with the
 * step's section expanded and scrolled to. Clicking a routing rule shows the Routing
 * Rules tab with that rule open. A page that holds the tab (in its URL) is told which tab
 * and section to show.
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));
vi.mock('../../review-queues/reviewer-assignment', () => ({ listReviewQueues: () => Promise.resolve([]) }));

import ConfigBuilder from '../ConfigBuilder';

const ROUTING = {
  tables: [
    {
      id: 'review-routing',
      rules: [
        {
          id: 'claims-first',
          label: 'Claims',
          enabled: true,
          conditions: [{ input: 'confidence_alert_count', path: '', aggregate: 'any', test: '> 0' }],
          actions: [{ type: 'review_queue', queue: 'default' }],
          reason: '',
        },
      ],
      default_outcome: { actions: [], reason: '' },
    },
  ],
  max_consecutive_placements: 3,
};

const FORM = {
  ocr: { backend: 'textract' },
  evaluation: { enabled: true },
  hitl: { enabled: true },
  routing: ROUTING,
};

const SCHEMA = {
  type: 'object',
  properties: {
    ocr: { type: 'object', order: 3, sectionLabel: 'OCR', properties: { backend: { type: 'string', title: 'OCR backend' } } },
    evaluation: {
      type: 'object',
      order: 9,
      sectionLabel: 'Evaluation (Optional)',
      collapsible: true,
      defaultExpanded: false,
      properties: { enabled: { type: 'boolean', title: 'Enabled' } },
    },
  },
};

const renderBuilder = (props: Partial<React.ComponentProps<typeof ConfigBuilder>> = {}): void => {
  render(
    <IntlProvider locale="en">
      <MemoryRouter>
        <ConfigBuilder schema={SCHEMA} formValues={FORM} routing={ROUTING} showRoutingTab showWorkflowTab {...props} />
      </MemoryRouter>
    </IntlProvider>,
  );
};

const tabs = () => createWrapper(document.body).findTabs()!;
const openWorkflow = (): void => {
  act(() => tabs().findTabLinkById('workflow')!.click());
};

const scrollIntoView = vi.fn();
beforeEach(() => {
  scrollIntoView.mockReset();
  Element.prototype.scrollIntoView = scrollIntoView;
});
afterEach(() => {
  delete (Element.prototype as Partial<Element>).scrollIntoView;
});

describe('the Workflow tab in the configuration editor', () => {
  it('comes first, and is where the editor opens', () => {
    renderBuilder();

    expect(
      tabs()
        .findTabLinks()
        .map((tab) => tab.getElement().textContent),
    ).toEqual(['Workflow', 'Processing Settings', 'Document Schema', 'Routing Rules']);
    expect(tabs().findActiveTab()!.getElement().textContent).toBe('Workflow');
  });

  it('opens the section of a step in Processing Settings, scrolled to', () => {
    renderBuilder();
    openWorkflow();

    fireEvent.click(screen.getByRole('button', { name: 'OCR, Textract' }));

    expect(tabs().findActiveTab()!.getElement().textContent).toBe('Processing Settings');
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(scrollIntoView.mock.contexts[0]).toBe(document.querySelector('[data-config-section="ocr"]'));
  });

  it('expands a collapsed section it opens', () => {
    renderBuilder();
    const header = (): Element | null => document.querySelector('[data-config-section="evaluation"] [aria-expanded]');
    act(() => tabs().findTabLinkById('configuration')!.click());
    expect(header()?.getAttribute('aria-expanded')).toBe('false');
    openWorkflow();

    fireEvent.click(screen.getByRole('button', { name: /^Evaluation/ }));

    expect(header()?.getAttribute('aria-expanded')).toBe('true');
    expect(scrollIntoView.mock.contexts[0]).toBe(document.querySelector('[data-config-section="evaluation"]'));
  });

  it('asks a page that holds the tab for the tab and the section to show', () => {
    const onTabChange = vi.fn();
    renderBuilder({ activeTabId: 'workflow', onTabChange });

    fireEvent.click(screen.getByRole('button', { name: 'OCR, Textract' }));
    fireEvent.click(screen.getByRole('button', { name: /^1 · Claims/ }));

    expect(onTabChange.mock.calls).toEqual([['configuration', { section: 'ocr' }], ['routing']]);
  });

  it('opens the section the page names, when it shows Processing Settings', () => {
    renderBuilder({ activeTabId: 'configuration', activeSectionId: 'evaluation', onTabChange: vi.fn() });

    expect(document.querySelector('[data-config-section="evaluation"] [aria-expanded]')?.getAttribute('aria-expanded')).toBe('true');
    expect(scrollIntoView.mock.contexts[0]).toBe(document.querySelector('[data-config-section="evaluation"]'));
  });

  it('opens a routing rule on the Routing Rules tab', () => {
    renderBuilder();
    openWorkflow();

    fireEvent.click(screen.getByRole('button', { name: /^1 · Claims/ }));

    expect(tabs().findActiveTab()!.getElement().textContent).toBe('Routing Rules');
    const open = createWrapper(document.body)
      .findAllModals()
      .filter((modal) => modal.isVisible());
    expect(open.map((modal) => modal.findHeader().getElement().textContent)).toEqual(['Routing rule claims-first']);
  });

  it("opens a routing rule of a hook point's table in that table, brought into view", () => {
    const ocrTable = {
      id: 'ocr-quality',
      label: 'OCR quality',
      stage: 'post_ocr',
      order: 50,
      rules: [
        {
          id: 'low-quality',
          label: 'Low quality',
          enabled: true,
          conditions: [{ input: 'confidence_alert_count', path: '', aggregate: 'any', test: '> 0' }],
          actions: [],
          reason: '',
        },
      ],
      default_outcome: { actions: [], reason: '' },
    };
    const routing = { ...ROUTING, tables: [...ROUTING.tables, ocrTable] };
    renderBuilder({ formValues: { ...FORM, routing }, routing });
    openWorkflow();

    fireEvent.click(screen.getByRole('button', { name: /^1 · Low quality/ }));

    expect(tabs().findActiveTab()!.getElement().textContent).toBe('Routing Rules');
    const open = createWrapper(document.body)
      .findAllModals()
      .filter((modal) => modal.isVisible());
    expect(open.map((modal) => modal.findHeader().getElement().textContent)).toEqual(['Routing rule low-quality']);
    const titleOf = (element: Element): string | null | undefined =>
      createWrapper(element).findContainer()?.findHeader()?.findHeader()?.findHeadingText().getElement().textContent;
    const scrolledTo = scrollIntoView.mock.contexts.filter((element) => (element as Element).matches('[data-testid="routing-table"]'));
    expect(scrolledTo.map((element) => titleOf(element as Element))).toEqual(['OCR quality']);
  });
});
