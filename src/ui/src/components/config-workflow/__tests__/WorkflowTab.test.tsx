// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Workflow tab draws the profile's form values. A step is a button that says what it
 * opens. Show disabled is off at first, brings back what is off, and is kept in the
 * browser. Hooks and tables the drawing leaves out are listed under it.
 */
import React from 'react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';

import WorkflowTab, { SHOW_DISABLED_STORAGE_KEY } from '../WorkflowTab';

const FORM = {
  ocr: { backend: 'textract', features: [{ name: 'LAYOUT' }] },
  classification: { strategy: 'combined', combined: { granularity: 'page', llm: { model: 'us.amazon.nova-2-lite-v1:0' } } },
  extraction: { model: 'us.anthropic.claude-sonnet-5', confidence: { mode: 'separate', model: 'us.amazon.nova-lite-v1:0' } },
  summarization: { enabled: false, model: 'us.anthropic.claude-haiku-4-5' },
  hitl: { enabled: false },
};

const renderTab = (props: Partial<React.ComponentProps<typeof WorkflowTab>> = {}): void => {
  render(
    <IntlProvider locale="en">
      <WorkflowTab formValues={FORM} {...props} />
    </IntlProvider>,
  );
};

afterEach(() => {
  window.localStorage.removeItem(SHOW_DISABLED_STORAGE_KEY);
});

describe('the Workflow tab', () => {
  it('draws the steps of the profile as buttons, each with its main setting', () => {
    renderTab({ onOpen: vi.fn() });

    expect(screen.getByRole('heading', { name: 'Document Flow when Processing' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'OCR, Textract, LAYOUT' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Extraction, claude-sonnet-5' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Summarization/ })).toBeNull();
    expect(screen.getByText('Once per section')).toBeTruthy();
  });

  it('opens the section of a step that is clicked', () => {
    const onOpen = vi.fn();
    renderTab({ onOpen });

    fireEvent.click(screen.getByRole('button', { name: /^Classification,/ }));

    expect(onOpen).toHaveBeenCalledWith({ kind: 'settings', section: 'classification' });
  });

  it('shows what is off with Show disabled, and keeps the choice', () => {
    renderTab({ onOpen: vi.fn() });
    const checkbox = createWrapper(document.body).findCheckbox()!;
    expect(checkbox.findNativeInput().getElement().checked).toBe(false);

    fireEvent.click(checkbox.findNativeInput().getElement());

    expect(screen.getByRole('button', { name: 'Summarization, Disabled' })).toBeTruthy();
    expect(window.localStorage.getItem(SHOW_DISABLED_STORAGE_KEY)).toBe('true');
    expect(screen.getAllByText('Disabled').length).toBeGreaterThan(1);
  });

  it('starts with Show disabled on when the browser kept it on', () => {
    window.localStorage.setItem(SHOW_DISABLED_STORAGE_KEY, 'true');
    renderTab();

    expect(screen.getByText('Summarization')).toBeTruthy();
  });

  it('explains the dotted arrow of an override in the legend, only when one is drawn', () => {
    renderTab();
    expect(screen.queryByText('Settings changed')).toBeNull();

    const escalate = {
      id: 'escalate',
      stage: 'post_classification',
      rules: [{ id: 'long', conditions: [], actions: [{ type: 'override', overrides: { 'extraction.model': 'm' } }] }],
    };
    renderTab({ formValues: { ...FORM, routing: { tables: [escalate] } } });

    expect(screen.getByText('Settings changed')).toBeTruthy();
    expect(document.querySelectorAll('polyline.workflow-edge-override')).toHaveLength(1);
  });

  it('lists a routing table at a stage it does not draw', () => {
    renderTab({ formValues: { ...FORM, routing: { tables: [{ id: 'later', stage: 'post_review', rules: [] }] } } });

    expect(screen.getByText('Not drawn')).toBeTruthy();
    expect(screen.getByText('Routing table later runs at post_review, a point this view does not draw yet.')).toBeTruthy();
  });
});

describe('the connections of the diagram', () => {
  it('are listed in words for a screen reader, with their labels, as the drawing hides them', () => {
    renderTab({ onOpen: vi.fn() });

    const list = screen.getByRole('list', { name: 'Connections' });
    const items = within(list)
      .getAllByRole('listitem')
      .map((item) => item.textContent);
    expect(items).toContain('OCR to Classification');
    expect(items).toContain('Upload to OCR');
    expect(items.length).toBeGreaterThan(5);
  });

  it('say which are off, while disabled items are shown', () => {
    window.localStorage.setItem(SHOW_DISABLED_STORAGE_KEY, 'true');
    renderTab({ onOpen: vi.fn() });

    const items = within(screen.getByRole('list', { name: 'Connections' }))
      .getAllByRole('listitem')
      .map((item) => item.textContent);
    expect(items.some((item) => item?.endsWith('(disabled)'))).toBe(true);
  });
});

describe('the label of an edge that runs a document again', () => {
  const rerun = (action: Record<string, unknown>) => ({
    ...FORM,
    routing: {
      tables: [{ id: 'poor-scans', stage: 'post_ocr', rules: [{ id: 'poor', label: 'Poor scan', conditions: [], actions: [action] }] }],
    },
  });
  const label = (text: string): HTMLElement => screen.getByText(text, { selector: '.workflow-edge-label' });

  it('keeps to the width its track leaves, with its whole text on hover', () => {
    const text = 'Profile plain-text, overrides: extraction.model, extraction.temperature';
    renderTab({
      formValues: rerun({
        type: 'run_from',
        start_at: 'classification',
        profile: 'plain-text',
        overrides: { 'extraction.model': 'm', 'extraction.temperature': 0.2 },
      }),
    });

    expect(label(text).title).toBe(text);
    expect(label(text).classList.contains('workflow-edge-label-fit')).toBe(true);
    expect(parseFloat(label(text).style.maxWidth)).toBeGreaterThan(0);
  });
});

describe('the Review Routing step with no table there', () => {
  it('draws the built-in routing rules of the system defaults, which it runs', () => {
    const defaults = {
      tables: [
        {
          id: 'review-routing',
          rules: [
            {
              id: 'builtin-confidence-alerts',
              label: 'Confidence alerts',
              conditions: [{ input: 'confidence_alert_count', test: '> 0' }],
              actions: [{ type: 'review_queue', queue: 'default' }],
            },
            { id: 'custom', label: 'Not built in', conditions: [], actions: [] },
          ],
        },
      ],
    };
    renderTab({
      onOpen: vi.fn(),
      defaults,
      formValues: { ...FORM, hitl: { enabled: true }, routing: { tables: [{ id: 'review-routing', stage: 'post_ocr', rules: [] }] } },
    });

    expect(screen.getByRole('button', { name: /^1 · Confidence alerts, → default/ })).toBeTruthy();
    expect(screen.queryByText(/Not built in/)).toBeNull();
  });
});

describe('the look of a hook', () => {
  // The diagram's styles: a hook must not look like a step that is off, which is dashed.
  const css = readFileSync(join(__dirname, '../WorkflowDiagram.css'), 'utf-8');
  const rule = (selector: string): string => {
    const start = css.indexOf(`${selector} {`);
    return start < 0 ? '' : css.slice(start, css.indexOf('}', start));
  };

  it('is solid, while a step that is off is dashed', () => {
    expect(rule('.workflow-shape-hook')).not.toBe('');
    expect(rule('.workflow-shape-hook')).not.toMatch(/stroke-dasharray/);
    expect(css).toMatch(/\.workflow-shape\.workflow-disabled,[^{]*\{[^}]*stroke-dasharray/);
  });

  it('has a stroke of its own colour, apart from the grey of what is off', () => {
    expect(rule('.workflow-shape-hook')).toMatch(/stroke: #0972d3/);
  });
});
