// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Row key field of a list of objects (#2857): it offers only the fields the
 * list's rows declare, stores one name as a string and several as a list, and
 * reports a stored key naming a field the rows do not have.
 */

import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import RowKeyField, { rowFieldNames, rowKeyValue, storedRowKey } from '../constraints/RowKeyField';
import { X_AWS_IDP_ROW_KEY } from '../../../constants/schemaConstants';

const notice = { name: 'Notice', attributes: { properties: { award_number: {}, action_type: {} } } };

describe('RowKeyField helpers', () => {
  it('reads the row fields from inline items or the referenced class', () => {
    expect(rowFieldNames({ type: 'array', items: { properties: { a: {}, b: {} } } }, [])).toEqual(['a', 'b']);
    expect(rowFieldNames({ type: 'array', items: { $ref: '#/$defs/Notice' } }, [notice])).toEqual(['award_number', 'action_type']);
    expect(rowFieldNames({ type: 'array' }, [notice])).toEqual([]);
  });

  it('stores one field as a string, several as a list, none as nothing', () => {
    expect(rowKeyValue([])).toBeUndefined();
    expect(rowKeyValue(['award_number'])).toBe('award_number');
    expect(rowKeyValue(['a', 'b'])).toEqual(['a', 'b']);
  });

  it('reads either stored form', () => {
    expect(storedRowKey({ [X_AWS_IDP_ROW_KEY]: 'award_number' })).toEqual(['award_number']);
    expect(storedRowKey({ [X_AWS_IDP_ROW_KEY]: ['a', 'b'] })).toEqual(['a', 'b']);
    expect(storedRowKey({})).toEqual([]);
  });
});

describe('RowKeyField', () => {
  it('renders nothing for a list whose rows declare no fields', () => {
    const { container } = render(
      <RowKeyField attribute={{ type: 'array', items: { type: 'string' } }} availableClasses={[]} onUpdate={vi.fn()} />,
    );
    expect(container.textContent).toBe('');
  });

  it('shows the label and the stored key', () => {
    render(
      <RowKeyField
        attribute={{ type: 'array', items: { $ref: '#/$defs/Notice' }, [X_AWS_IDP_ROW_KEY]: 'award_number' }}
        availableClasses={[notice]}
        onUpdate={vi.fn()}
      />,
    );
    expect(screen.getByText('Row key (optional)')).toBeTruthy();
    expect(screen.getByText('award_number')).toBeTruthy();
  });

  it('reports a stored key naming a field the rows do not have', () => {
    render(
      <RowKeyField
        attribute={{ type: 'array', items: { $ref: '#/$defs/Notice' }, [X_AWS_IDP_ROW_KEY]: 'award_no' }}
        availableClasses={[notice]}
        onUpdate={vi.fn()}
      />,
    );
    expect(screen.getByText(/award_no is not a field of this list’s rows/)).toBeTruthy();
  });

  // #2990: the field passed no `$defs`, so rows defined in the class's own `$defs`
  // read as unresolved, and the stored key as unknown, while Save accepted it.
  const ownDefs = {
    name: 'Grants',
    attributes: {
      properties: {},
      $defs: { Award: { type: 'object', properties: { award_number: {}, amount: {} } } },
    },
  };

  it('reads rows from the class’s own $defs, as the save check does', () => {
    const attribute = { type: 'array', items: { $ref: '#/$defs/Award' }, [X_AWS_IDP_ROW_KEY]: 'award_number' };
    expect(rowFieldNames(attribute, [], ownDefs)).toEqual(['award_number', 'amount']);
    render(<RowKeyField attribute={attribute} availableClasses={[]} selectedClass={ownDefs} onUpdate={vi.fn()} />);
    expect(screen.getByText('award_number')).toBeTruthy();
    expect(screen.queryByText(/is not a field of this list’s rows/)).toBeNull();
  });

  it('does not report a stored key on rows it cannot resolve', () => {
    render(
      <RowKeyField
        attribute={{ type: 'array', items: { $ref: '#/$defs/Missing' }, [X_AWS_IDP_ROW_KEY]: 'award_number' }}
        availableClasses={[notice]}
        selectedClass={ownDefs}
        onUpdate={vi.fn()}
      />,
    );
    expect(screen.getByText('award_number')).toBeTruthy();
    expect(screen.queryByText(/is not a field of this list’s rows/)).toBeNull();
  });
});
