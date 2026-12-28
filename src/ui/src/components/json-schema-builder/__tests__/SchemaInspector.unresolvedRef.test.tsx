// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The inspector says when the selected attribute refers to something nothing
 * resolves (#2996). `derefLocal`, like the backend, passes such a `$ref` through
 * unchanged, so the editor and extraction cannot tell what the attribute holds.
 */

import type { ComponentProps } from 'react';
import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import SchemaInspector from '../SchemaInspector';
import { X_AWS_IDP_DOCUMENT_TYPE } from '../../../constants/schemaConstants';

vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true, canDeleteConfig: false }) }));

const classWith = (properties: Record<string, unknown>) => ({
  id: 'c1',
  name: 'Grant',
  [X_AWS_IDP_DOCUMENT_TYPE]: true,
  attributes: { properties, required: [] },
});
const address = { id: 'c2', name: 'Address', attributes: { properties: { city: { type: 'string' } } } };

const inspect = (properties: Record<string, unknown>, name: string) =>
  render(
    <SchemaInspector
      selectedClass={classWith(properties) as ComponentProps<typeof SchemaInspector>['selectedClass']}
      selectedAttribute={properties[name] as Record<string, unknown>}
      selectedAttributeName={name}
      availableClasses={[address]}
      onUpdate={vi.fn()}
    />,
  );

describe('SchemaInspector unresolved references', () => {
  it('warns about a list whose rows refer to a class that does not exist', () => {
    inspect({ lines: { type: 'array', items: { $ref: '#/$defs/Adress' } } }, 'lines');
    expect(screen.getByText(/This attribute refers to #\/\$defs\/Adress, which is not resolved here/)).toBeTruthy();
  });

  it('warns about a reference in another form', () => {
    inspect({ home: { $ref: 'https://example.com/address.json' } }, 'home');
    expect(screen.getByText(/refers to https:\/\/example.com\/address.json/)).toBeTruthy();
  });

  it('says nothing for a reference to a class that exists, or about another attribute', () => {
    inspect({ home: { $ref: '#/$defs/Address' }, other: { $ref: '#/$defs/Missing' } }, 'home');
    expect(screen.queryByText(/This attribute refers to/)).toBeNull();
  });
});
