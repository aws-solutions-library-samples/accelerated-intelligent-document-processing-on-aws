// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The schema builder's validation messages: catalog text under `fr-CA` (every message comes
 * from a marked catalog), English without a provider. Names, types and keywords inside a message
 * are data and stay as stored.
 */
import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createIntl } from 'react-intl';
import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';
import { useSchemaValidation, validateClassShape } from '../useSchemaValidation';
import { validateIdpClassExtensions, designationProblem } from '../../utils/idpSchemaExtensions';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const frIntl = () => createIntl({ locale: 'fr-CA', messages: markedCatalog() as Record<string, MessageFormatElement[]> });
const MARKED = /^⟦.*⟧$/s;

const hook = async () => {
  const rendered = renderHookWithIntl(() => useSchemaValidation(), FR_CA);
  // The catalog arrives asynchronously, as the chunk does in the browser.
  await waitFor(() => expect(rendered.result.current.validateAttribute({}).errors[0]?.message).toMatch(/⟦/));
  return rendered.result.current;
};

describe('schema validation messages under fr-CA', () => {
  it('reads every attribute check from the catalog', async () => {
    const v = await hook();
    const messages = [
      v.validateAttribute(null),
      v.validateAttribute({}),
      v.validateAttribute({ type: 'string', minLength: 5, maxLength: 1 }),
      v.validateAttribute({ type: 'number', minimum: 1, exclusiveMinimum: 1, maximum: 2, exclusiveMaximum: 2 }),
      v.validateAttribute({ type: 'integer', minimum: 5, maximum: 1 }),
      v.validateAttribute({ type: 'array', minItems: 5, maxItems: 1, minContains: 5, maxContains: 1 }),
      v.validateAttribute({ type: 'object', minProperties: 5, maxProperties: 1 }),
      v.validateAttribute({ type: 'string', const: 'a', enum: ['a'], readOnly: true, writeOnly: true }),
    ].flatMap((r) => r.errors.map((e) => e.message));
    expect(messages).toHaveLength(11);
    for (const m of messages) expect(m).toMatch(MARKED);
  });

  it('reads the reference checks from the catalog, with the names in place', async () => {
    const v = await hook();
    const undef = v.validateReferences({ properties: { a: { $ref: '#/$defs/Missing' } } }, []);
    expect(undef[0].message).toBe('⟦Reference to undefined class: ⟧Missing');
    const circular = v.detectCircularReferences({ properties: { a: { $ref: '#/$defs/A' } } }, new Set(['A']), ['A']);
    expect(circular[0].message).toBe('⟦Circular reference detected: ⟧A -> A');
  });

  it('reads the class shape and extension checks from the catalog', async () => {
    const v = await hook();
    const shape = v.validateSchema({ attributes: 3, name: 4, description: 5 });
    expect(shape.errors.map((e) => e.message)).toEqual(['⟦must be string⟧', '⟦must be string⟧', '⟦must be object⟧']);
    const both = v.validateSchema({
      name: 'X',
      attributes: { properties: { instances: { type: 'string' }, other: { type: 'string' } } },
      'x-aws-idp-multi-instance': true,
      'x-aws-idp-instance-array': 'instances',
    });
    expect(both.errors.length).toBeGreaterThanOrEqual(3);
    for (const e of both.errors) expect(e.message).toMatch(MARKED);
  });

  it('reads the required-property error with the property in place', () => {
    const intl = frIntl();
    expect(validateClassShape({}, intl).map((e) => e.message)).toEqual([
      "⟦must have required property '⟧name⟦'⟧",
      "⟦must have required property '⟧attributes⟦'⟧",
    ]);
    expect(validateClassShape('x', intl)[0].message).toBe('⟦must be object⟧');
  });

  it('reads the instance array messages from the catalog, with the names in place', () => {
    const intl = frIntl();
    const cls = (props: Record<string, unknown>) => ({ attributes: { properties: props } });
    expect(designationProblem(cls({}), 'rows', intl)).toBe(
      '⟦Instance Array names "⟧rows⟦", which is not a property of this class. Available: ⟧⟦none⟧⟦.⟧',
    );
    expect(designationProblem(cls({ a: { type: 'string' }, rows: {} }), 'rows', intl)).toBe(
      '⟦Instance Array names "⟧rows⟦", which is type "⟧⟦unset⟧⟦" — it must be an array, because each element is one document.⟧',
    );
    expect(designationProblem(cls({ rows: { type: 'array', items: { type: 'string' } } }), 'rows', intl)).toBe(
      '⟦Instance Array names "⟧rows⟦", whose items are type "⟧string⟦" — each element must be an object representing one document.⟧',
    );
    const both = validateIdpClassExtensions(
      { attributes: { properties: {} }, 'x-aws-idp-multi-instance': true, 'x-aws-idp-instance-array': 'x' },
      [],
      intl,
    );
    expect(both[0].message).toMatch(MARKED);
    const notName = validateIdpClassExtensions({ attributes: { properties: {} }, 'x-aws-idp-instance-array': 5 }, [], intl);
    expect(notName[0].message).toBe('⟦Instance Array must be the name of a top-level array-of-objects property.⟧');
  });
});

describe('schema validation messages and a language switch', () => {
  it('words the next check in the new language and keeps the hook state', async () => {
    const rendered = renderHookWithIntl(() => useSchemaValidation(), FR_CA);
    await waitFor(() => expect(rendered.result.current.validateAttribute({}).errors[0]?.message).toMatch(/⟦/));
    const schema = { name: 'X', attributes: { properties: {} }, 'x-aws-idp-instance-array': 5 };
    expect(rendered.result.current.validateSchema(schema).errors[0].message).toMatch(/^⟦Instance Array must/);
    const before = rendered.result.current.validationErrors;
    rendered.setLocale('en');
    await waitFor(() =>
      expect(rendered.result.current.validateAttribute({}).errors[0].message).toBe(
        'Attribute must have a type, $ref, or composition keyword',
      ),
    );
    expect(rendered.result.current.validateSchema(schema).errors[0].message).toBe(
      'Instance Array must be the name of a top-level array-of-objects property.',
    );
    // Only the wording changed: the same problems are found, and the hook's own state is untouched.
    expect(rendered.result.current.validationErrors).toBe(before);
  });
});

describe('schema validation messages in English, without a provider', () => {
  it('keeps the wording the checks always had', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const v = result.current;
    expect(v.validateAttribute({ type: 'string', minLength: 5, maxLength: 1 }).errors[0].message).toBe(
      'minLength cannot be greater than maxLength',
    );
    expect(v.validateAttribute({}).errors[0].message).toBe('Attribute must have a type, $ref, or composition keyword');
    expect(v.validateAttribute(null).errors[0].message).toBe('Attribute must be an object');
    expect(v.validateReferences({ properties: { a: { $ref: '#/$defs/Missing' } } }, [])[0].message).toBe(
      'Reference to undefined class: Missing',
    );
    expect(v.detectCircularReferences({ properties: { a: { $ref: '#/$defs/A' } } }, new Set(['A']), ['A'])[0].message).toBe(
      'Circular reference detected: A -> A',
    );
    expect(validateClassShape({}).map((e) => e.message)).toEqual([
      "must have required property 'name'",
      "must have required property 'attributes'",
    ]);
    const cls = { attributes: { properties: {} } };
    expect(designationProblem(cls, 'rows')).toBe('Instance Array names "rows", which is not a property of this class. Available: none.');
    expect(designationProblem({ attributes: { properties: { rows: {} } } }, 'rows')).toBe(
      'Instance Array names "rows", which is type "unset" — it must be an array, because each element is one document.',
    );
    expect(designationProblem({ attributes: { properties: { rows: { type: 'array', items: { type: 'string' } } } } }, 'rows')).toBe(
      'Instance Array names "rows", whose items are type "string" — each element must be an object representing one document.',
    );
    const errors = validateIdpClassExtensions({
      attributes: { properties: { instances: { type: 'string' }, other: { type: 'string' } } },
      'x-aws-idp-multi-instance': true,
      'x-aws-idp-instance-array': 'instances',
    }).map((e) => e.message);
    expect(errors).toContain(
      'A class cannot set both Multi-instance Sections and Instance Array — they are mutually exclusive. Use Multi-instance when the class describes ONE record; use Instance Array when it already lists records.',
    );
    expect(errors).toContain(
      'Multi-instance Sections wraps this class in a top-level "instances" property, which would shadow the existing property of that name. Rename that property first.',
    );
    expect(validateIdpClassExtensions({ attributes: { properties: {} }, 'x-aws-idp-instance-array': 5 })[0].message).toBe(
      'Instance Array must be the name of a top-level array-of-objects property.',
    );
  });
});
