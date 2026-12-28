// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A stored row key can always be removed where the save check reports it (#2857):
 * changing an attribute's type away from a list drops its row key, and an attribute
 * still carrying one shows the Row key field even outside the list block.
 */

import { screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';
import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import SchemaInspector from '../SchemaInspector';
import { X_AWS_IDP_DOCUMENT_TYPE, X_AWS_IDP_ROW_KEY } from '../../../constants/schemaConstants';

vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true, canDeleteConfig: false }) }));

const docClass = { id: 'c1', name: 'Grant', [X_AWS_IDP_DOCUMENT_TYPE]: true, attributes: { properties: {}, required: [] } };
const keyedList = { type: 'array', items: { type: 'object', properties: { award_number: {} } }, [X_AWS_IDP_ROW_KEY]: 'award_number' };

describe('SchemaInspector row key', () => {
  it('drops the row key when the type changes away from a list', () => {
    const onUpdate = vi.fn();
    const { container } = render(
      <SchemaInspector selectedClass={docClass} selectedAttribute={keyedList} selectedAttributeName="history" onUpdate={onUpdate} />,
    );
    const typeSelect = createWrapper(container).findSelect();
    expect(typeSelect).not.toBeNull();
    typeSelect!.openDropdown();
    typeSelect!.selectOptionByValue('string');
    expect(onUpdate).toHaveBeenCalledWith(expect.objectContaining({ type: 'string', [X_AWS_IDP_ROW_KEY]: undefined }));
  });

  it('keeps the row key when the type stays a list', () => {
    const onUpdate = vi.fn();
    const { container } = render(
      <SchemaInspector
        selectedClass={docClass}
        selectedAttribute={{ ...keyedList, type: 'string' }}
        selectedAttributeName="history"
        onUpdate={onUpdate}
      />,
    );
    const typeSelect = createWrapper(container).findSelect();
    typeSelect!.openDropdown();
    typeSelect!.selectOptionByValue('array');
    const update = onUpdate.mock.calls.at(-1)?.[0] as Record<string, unknown>;
    expect(X_AWS_IDP_ROW_KEY in update).toBe(false);
  });

  it('shows the Row key field for a stored key outside the list block', () => {
    render(
      <SchemaInspector
        selectedClass={{ ...docClass, [X_AWS_IDP_DOCUMENT_TYPE]: false }}
        selectedAttribute={keyedList}
        selectedAttributeName="history"
        onUpdate={vi.fn()}
      />,
    );
    expect(screen.getByText('Row key (optional)')).toBeTruthy();
  });
});
