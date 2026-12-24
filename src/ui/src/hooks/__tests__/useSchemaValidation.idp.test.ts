// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Client-side preflight for the `x-aws-idp-*` class-level rules the backend
 * hard-rejects at config load.
 *
 * Before this, an invalid `x-aws-idp-instance-array` was shown with red errorText
 * reading "will be rejected on save" — and then Save worked, because Ajv only
 * checks standard JSON-Schema keywords and knew nothing about these extensions.
 * The rejection arrived later, from the server, on a configuration the user had
 * already been told was a problem.
 *
 * These mirror `validate_instance_array` and `validate_row_keys` in
 * `idp_common/config/models.py`, which stay authoritative; keep them in step.
 */

import { renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useSchemaValidation } from '../useSchemaValidation';

const validate = (cls: Record<string, unknown>) => {
  const { result } = renderHook(() => useSchemaValidation());
  return result.current.validateSchema(cls);
};

const cls = (overrides: Record<string, unknown> = {}, properties: Record<string, unknown> = { CheckNumber: { type: 'string' } }) => ({
  $id: 'Pay-Statement',
  name: 'Pay-Statement',
  type: 'object',
  'x-aws-idp-document-type': 'Pay-Statement',
  attributes: { properties, required: [] },
  ...overrides,
});

const recordsArray = { type: 'array', items: { type: 'object', properties: {} } };

describe('IDP class-level preflight validation', () => {
  it('accepts a class with neither key', () => {
    expect(validate(cls()).valid).toBe(true);
  });

  it('accepts a valid designation', () => {
    expect(validate(cls({ 'x-aws-idp-instance-array': 'records' }, { records: recordsArray })).valid).toBe(true);
  });

  it('accepts items declared as a $ref, which is what this editor emits', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const r = result.current.validateSchema(
      cls({ 'x-aws-idp-instance-array': 'records' }, { records: { type: 'array', items: { $ref: '#/$defs/Rec' } } }),
      [{ name: 'Rec', attributes: { properties: {} } }],
    );
    expect(r.valid).toBe(true);
  });

  it('rejects a designation naming a property that does not exist, and lists what does', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'nope' }, { records: recordsArray }));
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('not a property of this class') && e.message.includes('records'))).toBe(true);
  });

  it('rejects a designation naming a non-array property', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'CheckNumber' }));
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('must be an array'))).toBe(true);
  });

  it('rejects a designation whose items are explicitly a non-object', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'tags' }, { tags: { type: 'array', items: { type: 'string' } } }));
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('items are type "string"'))).toBe(true);
  });

  // ---------------------------------------------------------------------------
  // The preflight must not be STRICTER than the backend. It blocks Save, so a
  // shape `validate_instance_array` accepts must stay saveable — otherwise the
  // schema becomes unstorable in the UI and the only way out is the CLI.
  // ---------------------------------------------------------------------------

  it('accepts typeless items — a oneOf/allOf record, which the backend allows', () => {
    const r = validate(
      cls(
        { 'x-aws-idp-instance-array': 'records' },
        { records: { type: 'array', items: { oneOf: [{ type: 'object' }, { type: 'object' }] } } },
      ),
    );
    expect(r.valid).toBe(true);
  });

  it('accepts an array with no items at all, which the backend allows', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'records' }, { records: { type: 'array' } }));
    expect(r.valid).toBe(true);
  });

  it('accepts an empty items schema, which the backend allows', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'records' }, { records: { type: 'array', items: {} } }));
    expect(r.valid).toBe(true);
  });

  it('accepts items with properties but no explicit type', () => {
    const r = validate(
      cls({ 'x-aws-idp-instance-array': 'records' }, { records: { type: 'array', items: { properties: { A: { type: 'string' } } } } }),
    );
    expect(r.valid).toBe(true);
  });

  it('accepts an array property declared entirely by $ref, resolving it through $defs', () => {
    // `{"$ref": "#/$defs/RecordList"}` is the idiom this editor emits for a reusable
    // record type. Un-dereferenced the node has no `type`, so a naive check reports
    // 'type "unset" — it must be an array' and blocks Save on a valid schema.
    const schema = {
      name: 'Pay-Statement',
      'x-aws-idp-instance-array': 'records',
      attributes: {
        properties: { records: { $ref: '#/$defs/RecordList' } },
        $defs: { RecordList: { type: 'array', items: { type: 'object', properties: { A: { type: 'string' } } } } },
      },
    };
    expect(validate(schema).valid).toBe(true);
  });

  it('still rejects a $ref that resolves to a non-array', () => {
    const schema = {
      name: 'Pay-Statement',
      'x-aws-idp-instance-array': 'records',
      attributes: {
        properties: { records: { $ref: '#/$defs/OneRecord' } },
        $defs: { OneRecord: { type: 'object', properties: { A: { type: 'string' } } } },
      },
    };
    const r = validate(schema);
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('type "object"'))).toBe(true);
  });

  it('falls back to the un-dereferenced check when the $ref cannot be resolved', () => {
    // A dangling ref must degrade exactly as the backend's deref_schema does —
    // node returned as-is, then type-checked — not throw and not pass blindly.
    const r = validate(cls({ 'x-aws-idp-instance-array': 'records' }, { records: { $ref: '#/$defs/Missing' } }));
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('must be an array'))).toBe(true);
  });

  // ---------------------------------------------------------------------------
  // `derefLocal` walks user-supplied JSON. It must terminate and never throw —
  // this runs on every keystroke in the designer, so a hang or an exception here
  // takes the whole editor down.
  // ---------------------------------------------------------------------------

  it('terminates on a circular $ref instead of hanging', () => {
    const schema = {
      name: 'X',
      'x-aws-idp-instance-array': 'records',
      attributes: {
        properties: { records: { $ref: '#/$defs/A' } },
        $defs: { A: { $ref: '#/$defs/B' }, B: { $ref: '#/$defs/A' } },
      },
    };
    // Unresolvable in the end, so it degrades to the un-dereferenced type check.
    expect(validate(schema).valid).toBe(false);
  });

  it('does not throw on hostile or malformed $defs and $ref values', () => {
    const cases: unknown[] = [
      { records: { $ref: '#/$defs/__proto__' } },
      { records: { $ref: '#/$defs/constructor' } },
      { records: { $ref: '' } },
      { records: { $ref: 'https://example.com/schema.json' } },
      { records: { $ref: 42 } },
      { records: { type: 'array', items: { $ref: '#/$defs/__proto__' } } },
      { records: null },
      { records: [] },
    ];
    for (const properties of cases) {
      expect(() => validate({ name: 'X', 'x-aws-idp-instance-array': 'records', attributes: { properties, $defs: [] } })).not.toThrow();
    }
    // And nothing was written onto Object.prototype by resolving "__proto__".
    expect(({} as Record<string, unknown>).type).toBeUndefined();
  });

  it('rejects both keys on one class', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'records', 'x-aws-idp-multi-instance': true }, { records: recordsArray }));
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('mutually exclusive'))).toBe(true);
  });

  it('rejects multi-instance on a class that already declares "instances"', () => {
    const r = validate(cls({ 'x-aws-idp-multi-instance': true }, { CheckNumber: { type: 'string' }, instances: { type: 'string' } }));
    expect(r.valid).toBe(false);
    expect(r.errors.some((e) => e.message.includes('would shadow'))).toBe(true);
  });

  it('honours the stringified boolean a config round-trip can produce', () => {
    const r = validate(cls({ 'x-aws-idp-instance-array': 'records', 'x-aws-idp-multi-instance': 'true' }, { records: recordsArray }));
    expect(r.valid).toBe(false);
  });

  it('accepts an ALREADY-WRAPPED schema, which legitimately carries both keys', () => {
    // Produced at runtime and never stored — but rejecting a schema the pipeline
    // itself emits would be a nasty trap for anyone who round-trips one.
    const r = validate(cls({ 'x-aws-idp-multi-instance': true, 'x-aws-idp-instance-array': 'instances' }, { instances: recordsArray }));
    expect(r.valid).toBe(true);
  });

  it('reads properties from an exported class too, not only the designer shape', () => {
    const exported = {
      $id: 'Pay-Statement',
      name: 'Pay-Statement',
      type: 'object',
      'x-aws-idp-instance-array': 'CheckNumber',
      properties: { CheckNumber: { type: 'string' } },
    };
    expect(validate(exported).valid).toBe(false);
  });
});

describe('row key preflight (#2857)', () => {
  const validateWith = (c: Record<string, unknown>, classes: unknown[] = []) => {
    const { result } = renderHook(() => useSchemaValidation());
    return result.current.validateSchema(c, classes);
  };
  const notice = { name: 'Notice', attributes: { properties: { award_number: { type: 'string' } } } };
  const keyed = (key: unknown, items: Record<string, unknown> = { $ref: '#/$defs/Notice' }) =>
    cls({}, { history: { type: 'array', items, 'x-aws-idp-row-key': key } });

  it('accepts a key naming a field of the referenced row class', () => {
    expect(validateWith(keyed('award_number'), [notice]).valid).toBe(true);
  });

  it('blocks Save when the key names a field the rows do not have', () => {
    const result = validateWith(keyed('award_no'), [notice]);
    expect(result.valid).toBe(false);
    expect(result.errors[0].message).toContain('award_no');
    expect(result.errors[0].message).toContain('award_number');
  });

  it('checks inline rows too', () => {
    const result = validateWith(keyed(['a', 'b'], { type: 'object', properties: { a: {} } }));
    expect(result.valid).toBe(false);
    expect(result.errors[0].message).toContain('names b,');
  });

  it('blocks a key on an attribute that is not a list, or that names nothing', () => {
    expect(validateWith(cls({}, { title: { type: 'string', 'x-aws-idp-row-key': 'x' } })).valid).toBe(false);
    expect(validateWith(keyed(''), [notice]).valid).toBe(false);
  });

  it('does not judge a row key on rows it cannot resolve, and reports the reference instead', () => {
    // The row key check stays lenient there, as the backend's is. The reference itself
    // is what is wrong: no definition and no class is named Notice (#2996).
    const result = validateWith(keyed('anything'), []);
    expect(result.errors).toHaveLength(1);
    expect(result.errors[0].message).toContain('#/$defs/Notice');
    expect(result.errors[0].message).not.toContain('row key');
  });
});

describe('references nothing resolves (#2996)', () => {
  const validateWith = (c: Record<string, unknown>, classes: unknown[] = []) => {
    const { result } = renderHook(() => useSchemaValidation());
    return result.current.validateSchema(c, classes);
  };

  it('blocks Save on a local reference that names no definition and no class, and says where it is', () => {
    const result = validateWith(cls({}, { address: { $ref: '#/$defs/Adress' } }), [{ name: 'Address', attributes: { properties: {} } }]);
    expect(result.valid).toBe(false);
    expect(result.errors[0].path).toBe('/attributes/properties/address');
    expect(result.errors[0].message).toContain('#/$defs/Adress');
    // The refusal blocks the whole configuration, so it names the class it is in.
    expect(result.errors[0].message).toContain('The Pay-Statement class refers to');
  });

  it('finds one nested in a list, a composition or a definition', () => {
    const result = validateWith({
      ...cls({}, { lines: { type: 'array', items: { anyOf: [{ $ref: '#/$defs/Gone' }, { type: 'null' }] } } }),
      $defs: { Kept: { type: 'object', properties: { x: { $ref: '#/$defs/AlsoGone' } } } },
    });
    expect(result.errors.map((e) => e.path)).toEqual(['/attributes/properties/lines/items/anyOf/0', '/$defs/Kept/properties/x']);
  });

  it('accepts a reference to another class, to the class itself, or to its own $defs', () => {
    const own = {
      ...cls({}, { a: { $ref: '#/$defs/Other' }, b: { $ref: '#/$defs/Pay-Statement' }, c: { $ref: '#/$defs/Inner' } }),
      attributes: {
        properties: { a: { $ref: '#/$defs/Other' }, b: { $ref: '#/$defs/Pay-Statement' }, c: { $ref: '#/$defs/Inner' } },
        $defs: { Inner: { type: 'string' } },
      },
    };
    // As SchemaBuilder calls it: every class of the configuration, this one included.
    expect(validateWith(own, [own, { name: 'Other', attributes: { properties: {} } }]).valid).toBe(true);
  });

  it('does not block a reference in another form, which the backend does not follow either', () => {
    expect(validateWith(cls({}, { a: { $ref: 'https://example.com/schemas/address.json' } })).valid).toBe(true);
  });
});

describe('row keys the merge would not read (#2857)', () => {
  const validateWith = (c: Record<string, unknown>) => {
    const { result } = renderHook(() => useSchemaValidation());
    return result.current.validateSchema(c, []);
  };
  const row = (inner: Record<string, unknown> = {}) => ({
    type: 'array',
    items: {
      type: 'object',
      properties: { award_number: {}, budget: { type: 'array', items: { type: 'object', properties: { line: {} } }, ...inner } },
    },
  });

  it('blocks a row key on a list nested inside a row', () => {
    const result = validateWith(cls({}, { history: row({ 'x-aws-idp-row-key': 'line' }) }));
    expect(result.valid).toBe(false);
    expect(result.errors[0].message).toContain('nested list');
  });

  it('blocks a row key on a class that is not a document type', () => {
    const rowClass = { name: 'Notice', attributes: { properties: { budget: { ...row(), 'x-aws-idp-row-key': 'award_number' } } } };
    expect(validateWith(rowClass).valid).toBe(false);
  });

  it('blocks a row key on a multi-instance class', () => {
    const c = cls({ 'x-aws-idp-multi-instance': true }, { history: { ...row(), 'x-aws-idp-row-key': 'award_number' } });
    const result = validateWith(c);
    expect(result.valid).toBe(false);
    expect(result.errors.map((e) => e.message).join(' ')).toContain('Multi-instance');
  });

  it('still accepts a top-level row key on a document class', () => {
    expect(validateWith(cls({}, { history: { ...row(), 'x-aws-idp-row-key': 'award_number' } })).valid).toBe(true);
  });
});

describe('row key on rows that are not objects (#2857)', () => {
  it('blocks Save, as the backend refuses it', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const c = cls({}, { tags: { type: 'array', items: { type: 'string' }, 'x-aws-idp-row-key': 'x' } });
    const res = result.current.validateSchema(c, []);
    expect(res.valid).toBe(false);
    expect(res.errors[0].message).toContain('not objects');
  });
});

describe('row key save check language (#2857)', () => {
  it('formats its messages in the UI locale when there is a provider', async () => {
    const { IntlProvider } = await import('react-intl');
    const React = await import('react');
    const wrapper = ({ children }: { children: React.ReactNode }) =>
      React.createElement(
        IntlProvider,
        { locale: 'fr-CA', messages: { 'schemaBuilder.rowKey.validation.notAList': 'pas une liste : {field}' } },
        children,
      );
    const { result } = renderHook(() => useSchemaValidation(), { wrapper });
    const res = result.current.validateSchema(cls({}, { title: { type: 'string', 'x-aws-idp-row-key': 'x' } }), []);
    expect(res.errors[0].message).toBe('pas une liste : title');
  });
});

describe('row key on a multi-instance wrapper (#2857)', () => {
  it('still blocks Save, as the backend refuses it', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const wrapper = cls(
      { 'x-aws-idp-multi-instance': true },
      { instances: { type: 'array', items: { type: 'object', properties: { a: {} } }, 'x-aws-idp-row-key': 'a' } },
    );
    expect(result.current.validateSchema(wrapper, []).valid).toBe(false);
  });

  it('still accepts the wrapper itself', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const wrapper = cls(
      { 'x-aws-idp-multi-instance': true },
      { instances: { type: 'array', items: { type: 'object', properties: { a: {} } } } },
    );
    expect(result.current.validateSchema(wrapper, []).valid).toBe(true);
  });
});

describe('row key in $defs (#2857)', () => {
  const rowDef = { type: 'object', properties: { award_number: {} } };
  const exported = (defs: Record<string, unknown>, history: Record<string, unknown>) => ({
    ...cls({}, { history }),
    attributes: { properties: { history }, required: [], $defs: defs },
  });
  it('blocks a key on a definition no top-level property references directly', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const c = exported(
      { Notice: { ...rowDef, 'x-aws-idp-row-key': 'award_number' } },
      { type: 'array', items: { $ref: '#/$defs/Notice' } },
    );
    expect(result.current.validateSchema(c, []).valid).toBe(false);
  });
  it('accepts a key on a list definition a top-level property references', () => {
    const { result } = renderHook(() => useSchemaValidation());
    const c = exported({ History: { type: 'array', items: rowDef, 'x-aws-idp-row-key': 'award_number' } }, { $ref: '#/$defs/History' });
    expect(result.current.validateSchema(c, []).valid).toBe(true);
  });
});
