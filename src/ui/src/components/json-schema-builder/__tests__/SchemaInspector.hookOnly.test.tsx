// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A document class's model overrides in a hook-only profile: the global default or
 * LambdaHook, nothing else, with the reason, and a warning for an override that still
 * names another model. In any other profile the full list is offered, with no notes.
 * The Configuration page tells the editor through HookOnlyProfileContext.
 */
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { createIntl } from 'react-intl';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true, canDeleteConfig: false }) }));

import SchemaInspector from '../SchemaInspector';
import { HookOnlyProfileContext } from '../../../contexts/hook-only-profile';
import { EXTRACTION_MODEL_OVERRIDE_OPTIONS, localizeOptions } from '../../../constants/schemaConstants';

const OVERRIDES = ['Extraction Model Override (Optional)', 'Escalation Model Override (Optional)'];

const renderInspector = (hookOnly: boolean, overrides: Record<string, unknown> = {}) => {
  const { container } = renderWithIntl(
    <HookOnlyProfileContext.Provider value={hookOnly}>
      <SchemaInspector
        selectedClass={{
          id: 'c1',
          name: 'Invoice',
          'x-aws-idp-document-type': true,
          attributes: { properties: {}, required: [] },
          ...overrides,
        }}
        onUpdate={vi.fn()}
      />
    </HookOnlyProfileContext.Provider>,
  );
  const field = (label: string) =>
    createWrapper(container)
      .findAllFormFields()
      .find((f) => f.findLabel()?.getElement().textContent === label)!;
  const options = (label: string): string[] => {
    const select = field(label).findControl()!.findSelect()!;
    select.openDropdown();
    return select
      .findDropdown()
      .findOptions()
      .map((o) => o.findLabel().getElement().textContent ?? '');
  };
  return { field, options };
};

describe("a class's model overrides", () => {
  it.each(OVERRIDES)('%s offers only the global default and LambdaHook in a hook-only profile', (label) => {
    const page = renderInspector(true);

    expect(page.options(label)).toEqual(['(Use global default)', 'LambdaHook']);
    expect(page.field(label).findConstraint()!.getElement().textContent).toBe(
      'Hook-only profile: an override can only be LambdaHook, or empty to use the global setting.',
    );
    expect(page.field(label).findWarning()).toBeNull();
  });

  it('flags an override that still names another model', () => {
    const page = renderInspector(true, { 'x-aws-idp-extraction-model': 'us.amazon.nova-pro-v1:0' });

    expect(page.field(OVERRIDES[0]).findWarning()!.getElement().textContent).toBe(
      'us.amazon.nova-pro-v1:0 is not allowed in a hook-only profile, and a save is refused: choose LambdaHook.',
    );
  });

  it.each(OVERRIDES)('%s offers the full list, with no notes, in any other profile', (label) => {
    const page = renderInspector(false, { 'x-aws-idp-extraction-model': 'us.amazon.nova-pro-v1:0' });

    expect(page.options(label)).toEqual(
      localizeOptions(createIntl({ locale: 'en' }), EXTRACTION_MODEL_OVERRIDE_OPTIONS).map((o) => o.label),
    );
    expect(page.field(label).findConstraint()).toBeNull();
    expect(page.field(label).findWarning()).toBeNull();
  });
});
