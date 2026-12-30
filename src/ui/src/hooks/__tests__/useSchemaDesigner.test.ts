// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Regression tests for useSchemaDesigner.
 *
 * Critical contract: partial updates passed via updateClass / updateAttribute
 * MUST preserve unknown keys on the underlying object. This is what allows
 * users to author extension fields (e.g. `x-aws-idp-page-types`) in the YAML
 * tab and edit other class properties via the form without silently dropping
 * the YAML-only extensions. Several `x-aws-idp-*` fields don't yet have form
 * widgets — if a future refactor switches to spread-from-form-state, this
 * contract would silently break.
 */

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useSchemaDesigner } from '../useSchemaDesigner';

// A Policy Discovery upload record (#608), as rules_discovery.py writes it.
const UPLOADS = [
  { uploadId: 'u1', document: 'ch1.pdf', savedAt: '2026-11-20T10:00:00+00:00', mode: 'append', rules: ['rule_a'], superseded: [] },
];

describe('useSchemaDesigner unknown-extension preservation', () => {
  it('updateClass preserves arbitrary x-aws-idp-* keys not touched by the update', () => {
    const { result } = renderHook(() => useSchemaDesigner());

    let classId = '';
    act(() => {
      const cls = result.current.addClass('TestClass');
      classId = cls.id;
    });

    // Seed a class with an unknown extension (as if loaded from YAML).
    act(() => {
      result.current.updateClass(classId, {
        'x-aws-idp-page-types': [{ name: 'AccountSummary' }],
        'x-aws-idp-future-extension': { foo: 'bar' },
      });
    });

    // Now do a partial update that touches a different field. The unknown
    // keys must remain.
    act(() => {
      result.current.updateClass(classId, { description: 'updated' });
    });

    const cls = result.current.classes.find((c) => c.id === classId);
    expect(cls).toBeDefined();
    expect(cls!.description).toBe('updated');
    expect(cls!['x-aws-idp-page-types']).toEqual([{ name: 'AccountSummary' }]);
    expect(cls!['x-aws-idp-future-extension']).toEqual({ foo: 'bar' });
  });

  it('updateAttribute preserves arbitrary x-aws-idp-* keys not touched by the update', () => {
    const { result } = renderHook(() => useSchemaDesigner());

    let classId = '';
    act(() => {
      const cls = result.current.addClass('TestClass');
      classId = cls.id;
    });

    act(() => {
      result.current.addAttribute(classId, 'AccountNumber', 'string');
    });

    // Seed unknown extensions on the attribute.
    act(() => {
      result.current.updateAttribute(classId, 'AccountNumber', {
        'x-aws-idp-source-page-types': ['AccountSummary'],
        'x-aws-idp-future-attr-extension': 42,
      });
    });

    // Touch an unrelated field.
    act(() => {
      result.current.updateAttribute(classId, 'AccountNumber', { description: 'primary id' });
    });

    const cls = result.current.classes.find((c) => c.id === classId);
    const attr = cls?.attributes.properties.AccountNumber;
    expect(attr).toBeDefined();
    expect(attr!.description).toBe('primary id');
    expect(attr!['x-aws-idp-source-page-types']).toEqual(['AccountSummary']);
    expect(attr!['x-aws-idp-future-attr-extension']).toBe(42);
  });

  it('exportSchema preserves x-aws-idp-instance-array on a document class', () => {
    // Regression: the export allow-list is hand-maintained per key, so a
    // class-level extension missing from it is SILENTLY ERASED the first time a
    // user opens and saves that class in the Document Schema editor. The key
    // would work fine via YAML/CLI and then vanish on the next UI edit.
    const { result } = renderHook(() => useSchemaDesigner());

    let classId = '';
    act(() => {
      const cls = result.current.addClass('PatientPacket');
      classId = cls.id;
    });

    act(() => {
      result.current.updateClass(classId, {
        'x-aws-idp-document-type': true,
        'x-aws-idp-instance-array': 'records',
      });
    });

    const exported = result.current.exportSchema();
    expect(exported).not.toBeNull();
    const cls = exported!.find((c) => c['x-aws-idp-instance-array'] !== undefined);
    expect(cls).toBeDefined();
    expect(cls!['x-aws-idp-instance-array']).toBe('records');
  });

  it('exportSchema preserves x-aws-idp-multi-instance on a document class', () => {
    // Same regression as the instance-array test above. There are THREE
    // hand-maintained allow-lists (two import paths + export); missing any one
    // silently erases the flag the first time a user opens and saves the class,
    // and a class that silently loses the flag reverts to extracting ONE record
    // out of N with no error anywhere.
    const { result } = renderHook(() => useSchemaDesigner());

    let classId = '';
    act(() => {
      const cls = result.current.addClass('PayStatement');
      classId = cls.id;
    });

    act(() => {
      result.current.updateClass(classId, {
        'x-aws-idp-document-type': true,
        'x-aws-idp-multi-instance': true,
      });
    });

    // Touch an unrelated field, the way the editor does on any edit.
    act(() => {
      result.current.updateClass(classId, { description: 'a pay statement' });
    });

    const exported = result.current.exportSchema();
    expect(exported).not.toBeNull();
    const cls = exported!.find((c) => c['x-aws-idp-multi-instance'] !== undefined);
    expect(cls).toBeDefined();
    expect(cls!['x-aws-idp-multi-instance']).toBe(true);
  });

  it('exportSchema preserves x-aws-idp-allow-integrated-lists and the evaluation match threshold', () => {
    // The Prompt Preview alert tells the user to set the flag; the Schema
    // Builder must not erase it on the next unrelated edit (it did — the three
    // allow-lists did not know the key, and the same loss hit the evaluation
    // match threshold).
    const { result } = renderHook(() => useSchemaDesigner());

    let classId = '';
    act(() => {
      const cls = result.current.addClass('Invoice');
      classId = cls.id;
    });
    act(() => {
      result.current.updateClass(classId, {
        'x-aws-idp-document-type': true,
        'x-aws-idp-allow-integrated-lists': true,
        'x-aws-idp-evaluation-match-threshold': 0.8,
      });
    });
    act(() => {
      result.current.updateClass(classId, { description: 'an invoice' });
    });

    const exported = result.current.exportSchema();
    expect(exported).not.toBeNull();
    const cls = exported!.find((c) => c.$id === 'Invoice');
    expect(cls).toBeDefined();
    expect(cls!['x-aws-idp-allow-integrated-lists']).toBe(true);
    expect(cls!['x-aws-idp-evaluation-match-threshold']).toBe(0.8);
  });

  it('a loaded policy class keeps its x-aws-idp-policy-group through an edit and export', () => {
    // Policy Discovery finds a group's class again by this key (#608). The next
    // step after a discovery run is adding a regex here, so losing the key on that
    // save would make the group's next upload start a second class.
    const policyClass = {
      $schema: 'https://json-schema.org/draft/2020-12/schema',
      $id: 'NCCI_Policy_Manual',
      'x-aws-idp-policy-type': 'NCCI_Policy_Manual',
      'x-aws-idp-policy-group': 'NCCI Policy Manual',
      'x-aws-idp-policy-uploads': UPLOADS,
      type: 'object',
      rule_properties: { rule_a: { type: 'string', description: 'Is A true?' } },
    };
    const { result } = renderHook(() => useSchemaDesigner([policyClass], true));
    const classId = result.current.classes[0].id;
    act(() => {
      result.current.updateClass(classId, { 'x-aws-idp-document-name-regex': '(?i).*ncci.*' });
    });

    const exported = result.current.exportSchema();
    expect(exported).not.toBeNull();
    const cls = exported!.find((c) => c.$id === 'NCCI_Policy_Manual');
    expect(cls).toBeDefined();
    expect(cls!['x-aws-idp-policy-group']).toBe('NCCI Policy Manual');
    expect(cls!['x-aws-idp-document-name-regex']).toBe('(?i).*ncci.*');
    // The record of which upload supplied and superseded which rule survives too.
    expect(cls!['x-aws-idp-policy-uploads']).toEqual(UPLOADS);
  });

  it('a policy class carrying the legacy page-content key exports it under the current key', () => {
    // Rule validation reads x-aws-idp-page-content-regex when the current key is
    // absent (#2974); dropping it on save would leave the class unmatched.
    const policyClass = {
      $id: 'Medicare',
      'x-aws-idp-policy-type': 'Medicare',
      'x-aws-idp-page-content-regex': '(?i)medicare number',
      type: 'object',
      rule_properties: { rule_a: { type: 'string', description: 'Is A true?' } },
    };
    for (const initial of [[policyClass], policyClass]) {
      const { result } = renderHook(() => useSchemaDesigner(initial, true));
      act(() => {
        result.current.updateClass(result.current.classes[0].id, { description: 'edited' });
      });
      const cls = result.current.exportSchema()!.find((c) => c.$id === 'Medicare');
      expect(cls!['x-aws-idp-document-page-content-regex']).toBe('(?i)medicare number');
      expect(cls!['x-aws-idp-page-content-regex']).toBeUndefined();
    }
  });

  it('a policy class loaded as a single schema object keeps its x-aws-idp-policy-group', () => {
    // The legacy single-object branch of the import has its own preserve list.
    const { result } = renderHook(() =>
      useSchemaDesigner(
        {
          $id: 'NCCI_Policy_Manual',
          'x-aws-idp-policy-type': 'NCCI_Policy_Manual',
          'x-aws-idp-policy-group': 'NCCI Policy Manual',
          'x-aws-idp-policy-uploads': UPLOADS,
          type: 'object',
          rule_properties: { rule_a: { type: 'string', description: 'Is A true?' } },
        },
        true,
      ),
    );
    const exported = result.current.exportSchema();
    const cls = exported!.find((c) => c.$id === 'NCCI_Policy_Manual');
    expect(cls).toBeDefined();
    expect(cls!['x-aws-idp-policy-group']).toBe('NCCI Policy Manual');
    expect(cls!['x-aws-idp-policy-uploads']).toEqual(UPLOADS);
  });

  it.each([
    ['as an array of classes', (cls: Record<string, unknown>) => [cls]],
    ['as a single schema object', (cls: Record<string, unknown>) => cls],
  ])('a loaded class keeps its x-aws-idp-decision-model-description %s', (_label, wrap) => {
    // The decision-model section labeler reads this key instead of the class
    // description (#2040); each import path and the export has its own allow-list.
    const visual = 'a typed formal letter with a salutation and a signature';
    const letter = {
      $schema: 'https://json-schema.org/draft/2020-12/schema',
      $id: 'Letter',
      'x-aws-idp-document-type': 'Letter',
      'x-aws-idp-decision-model-description': visual,
      type: 'object',
      description: 'Formal correspondence between parties.',
      properties: { sender: { type: 'string' } },
    };
    const { result } = renderHook(() => useSchemaDesigner(wrap(letter)));
    const classId = result.current.classes[0].id;
    act(() => {
      result.current.updateClass(classId, { description: 'A letter.' });
    });

    const exported = result.current.exportSchema();
    const cls = exported!.find((c) => c.$id === 'Letter');
    expect(cls).toBeDefined();
    expect(cls!['x-aws-idp-decision-model-description']).toBe(visual);
    expect(cls!.description).toBe('A letter.');
  });

  it('updateAttribute removes a key when the update value is undefined', () => {
    // Documents the existing semantics so we don't accidentally regress them
    // when changing the preservation behavior above.
    const { result } = renderHook(() => useSchemaDesigner());

    let classId = '';
    act(() => {
      const cls = result.current.addClass('TestClass');
      classId = cls.id;
    });

    act(() => {
      result.current.addAttribute(classId, 'Field', 'string');
      result.current.updateAttribute(classId, 'Field', {
        'x-aws-idp-source-page-types': ['A'],
      });
    });

    act(() => {
      result.current.updateAttribute(classId, 'Field', {
        'x-aws-idp-source-page-types': undefined,
      });
    });

    const attr = result.current.classes.find((c) => c.id === classId)?.attributes.properties.Field;
    expect(attr).toBeDefined();
    expect('x-aws-idp-source-page-types' in attr!).toBe(false);
  });
});

/**
 * Importing a schema with an inline object extracts that object into a shared
 * class and points the original property at it. The property becomes a bare
 * `$ref` — the same shape both reference-picking routes in the UI write, so an
 * imported reference and a hand-built one are indistinguishable afterwards
 * (GitHub #957). `type` belongs to the extracted `$defs` entry; left beside the
 * `$ref` it would be what `resolveAttributeType` reads instead of the pointer.
 */
describe('useSchemaDesigner inline-object extraction', () => {
  const schemaWithInlineObject = {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    $id: 'Invoice',
    'x-aws-idp-document-type': 'Invoice',
    type: 'object',
    properties: {
      shipsTo: {
        type: 'object',
        description: 'Where the goods go',
        properties: { street: { type: 'string' } },
        required: ['street'],
      },
    },
  };

  it('leaves the extracted reference as a bare $ref, with no sibling type', () => {
    const { result } = renderHook(() => useSchemaDesigner(schemaWithInlineObject));

    const invoice = result.current.classes.find((c) => c.name === 'Invoice');
    expect(invoice).toBeDefined();
    expect(invoice!.attributes.properties.shipsTo).toEqual({
      $ref: '#/$defs/shipsTo',
      description: 'Where the goods go',
    });

    // The shape moved to the extracted class rather than being lost.
    const extracted = result.current.classes.find((c) => c.name === 'shipsTo');
    expect(extracted).toBeDefined();
    expect(extracted!.attributes.properties.street).toEqual({ type: 'string' });
    expect(extracted!.attributes.required).toEqual(['street']);
  });
});

/**
 * A `$defs` entry declares its own type, and it does not have to be `object`.
 * `{"type": "string", "enum": [...]}` is a legal definition, one the backend reads
 * correctly by following the pointer, and one a configuration can be authored with by
 * hand or by CLI. Building every entry as `{type: 'object', properties}` and writing
 * every one back the same way destroyed such a definition the first time its class was
 * opened in the Schema Builder and saved: its type, its enum and any constraint keywords
 * were gone and it was rewritten as an empty object.
 */
describe('useSchemaDesigner $defs definitions that are not objects', () => {
  const STATE_CODE = { type: 'string', enum: ['CA', 'NY'], pattern: '^[A-Z]{2}$' };

  const schemaWithScalarDef = {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    $id: 'Invoice',
    'x-aws-idp-document-type': 'Invoice',
    type: 'object',
    properties: { state: { $ref: '#/$defs/StateCode' } },
    $defs: { StateCode: STATE_CODE },
  };

  it('round-trips a scalar enum definition through a load and a save', () => {
    const { result } = renderHook(() => useSchemaDesigner(schemaWithScalarDef));

    const exported = result.current.exportSchema();

    expect(exported).toHaveLength(1);
    expect(exported![0].$defs!.StateCode).toEqual(STATE_CODE);
  });

  it('holds the definition on the class, so editing the class does not flatten it', () => {
    const { result } = renderHook(() => useSchemaDesigner(schemaWithScalarDef));

    const stateCode = result.current.classes.find((c) => c.name === 'StateCode');
    expect(stateCode).toBeDefined();
    expect(stateCode!.attributes.type).toBe('string');
    expect(stateCode!.attributes.enum).toEqual(['CA', 'NY']);

    // An unrelated edit to the class still exports the definition intact.
    act(() => {
      result.current.updateClass(stateCode!.id, { description: 'Two-letter state code' });
    });

    expect(result.current.exportSchema()![0].$defs!.StateCode).toEqual({
      ...STATE_CODE,
      description: 'Two-letter state code',
    });
  });

  /**
   * A definition that declares no type but does describe its own shape gets no type
   * invented for it. `{"enum": ["A","B"]}` is such a definition, and `{type: 'object',
   * enum: [...], properties: {}}` matches nothing: the enum's members are strings.
   *
   * The body is a schema node like any other, so it is sanitized: a designer key that a
   * saved schema or a hand edit left on it does not reach `$defs`.
   */
  it('invents no type for a typeless enum definition, and strips designer keys from it', () => {
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { grade: { $ref: '#/$defs/Grade' } },
        $defs: { Grade: { enum: ['A', 'B'], schemaId: 99, id: 'zz' } },
      }),
    );

    expect(result.current.exportSchema()![0].$defs!.Grade).toEqual({ enum: ['A', 'B'] });
  });

  /**
   * An alias — a definition that is only a pointer at another one — keeps the bare `$ref`
   * that every other reference in the schema uses, and the class it points at is emitted
   * into `$defs`. A `$ref` published beside a `type` is the contradiction
   * `refAttributeUpdates` exists to prevent; a `$ref` published with its target missing is
   * a pointer that resolves to nothing, which `config/schema_utils.py` logs as dangling
   * and then hands to the model as an untyped leaf.
   */
  it('keeps an alias definition bare and emits what it points at', () => {
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { holder: { $ref: '#/$defs/HolderAlias' } },
        $defs: {
          HolderAlias: { $ref: '#/$defs/Holder' },
          Holder: { type: 'object', properties: { name: { type: 'string' } } },
        },
      }),
    );

    const defs = result.current.exportSchema()![0].$defs!;
    expect(defs.HolderAlias).toEqual({ $ref: '#/$defs/Holder' });
    expect(defs.Holder).toEqual({ type: 'object', properties: { name: { type: 'string' } } });
  });

  it('emits the item target of an array definition', () => {
    // The reference sits on the definition body's own `items`, not on a property, so a
    // walk seeded only from `properties` never reaches it.
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { rows: { $ref: '#/$defs/LineItems' } },
        $defs: {
          LineItems: { type: 'array', items: { $ref: '#/$defs/LineItem' } },
          LineItem: { type: 'object', properties: { sku: { type: 'string' } } },
        },
      }),
    );

    const defs = result.current.exportSchema()![0].$defs!;
    expect(defs.LineItems).toEqual({ type: 'array', items: { $ref: '#/$defs/LineItem' } });
    expect(Object.keys(defs)).toContain('LineItem');
  });

  /**
   * A definition that declares no type but is not an object either — an array, a constrained
   * string, an alias — gets no type invented for it. The rule is an allow-list of
   * object-applicable keywords rather than a list of keywords that mean something else,
   * because the latter cannot be completed: `items`, `contains`, `prefixItems`, `pattern`,
   * `format`, `minLength`, `multipleOf`, `uniqueItems` and more all qualify, and each one
   * missed is a definition published with a type it contradicts.
   */
  it.each([
    ['an array of a shared class', { items: { $ref: '#/$defs/Address' } }],
    ['a contains constraint', { contains: { type: 'string' } }],
    ['a tuple', { prefixItems: [{ type: 'string' }] }],
    ['a constrained string', { pattern: '^[A-Z]{2}$' }],
    ['a formatted value', { format: 'date' }],
  ])('invents no type for a typeless definition that is %s', (_label, body) => {
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { thing: { $ref: '#/$defs/Thing' } },
        $defs: { Thing: body, Address: { type: 'object', properties: {} } },
      }),
    );

    expect(result.current.exportSchema()![0].$defs!.Thing).toEqual(body);
  });

  it.each([
    ['an object with properties', { properties: { q: { type: 'string' } } }],
    ['an empty body', {}],
    ['an object with an object-only constraint', { additionalProperties: false, properties: { q: { type: 'string' } } }],
  ])('still supplies object for a typeless definition that is %s', (_label, body) => {
    // 113 of the 232 `$defs` entries shipped here are typeless with properties, and every
    // one has always been written out as an object. The allow-list is what keeps that true;
    // `useSchemaDesigner.shippedSchemas.test.ts` measures it over the real files.
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { thing: { $ref: '#/$defs/Thing' } },
        $defs: { Thing: body },
      }),
    );

    expect(result.current.exportSchema()![0].$defs!.Thing).toMatchObject({ type: 'object' });
  });

  /**
   * `SchemaCanvas` renders "Add first attribute" for any zero-attribute class, and a
   * definition that is not an object has no attributes — so this is the reachable route by
   * which the editor could re-create the contradiction the round-trip fix removes.
   *
   * The condition has to cover a body that declares **no** type, not only one declaring a
   * non-object type, because typeless is exactly the state preserved for an alias or an
   * enumeration. For the alias the consequence of missing it is worse than a contradiction:
   * the sanitizer strips `properties` beside a `$ref`, so the attribute just added would
   * disappear on export with nothing said.
   */
  it.each([
    ['a declared scalar', { type: 'string', pattern: '^a$', minLength: 2, multipleOf: 3 }],
    ['a typeless enum', { enum: ['A', 'B'] }],
    ['a typeless const', { const: 'x' }],
    ['a typeless composition', { oneOf: [{ type: 'string' }] }],
    ['an alias', { $ref: '#/$defs/Address' }],
  ])('converts %s to an object when it gains an attribute, keeping the attribute', (_label, body) => {
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { thing: { $ref: '#/$defs/Thing' } },
        $defs: { Thing: body, Address: { type: 'object', properties: {} } },
      }),
    );

    const thing = result.current.classes.find((c) => c.name === 'Thing')!;
    act(() => {
      result.current.addAttribute(thing.id, 'line1', 'string');
    });

    // Nothing of the old shape survives — the residue is complete by construction, since
    // every keyword the object allow-list does not cover described it.
    expect(result.current.exportSchema()![0].$defs!.Thing).toEqual({
      type: 'object',
      properties: { line1: { type: 'string', description: '' } },
    });
  });

  /**
   * Sanitization runs over every node of every export, hand-authored ones included, so it
   * must remove from a `$ref` node only what genuinely conflicts with delegating the type to
   * the referenced entry. `minProperties`, `maxProperties` and `additionalProperties` beside
   * a `$ref` are the documented draft-2020-12 way to constrain a reference: nothing reads
   * them, they contradict nothing, and deleting them loses authored intent.
   *
   * `refAttributeUpdates` clears the wider set because it is a *write* — the user turning a
   * property into a reference, where stale inline-object state is the thing being replaced.
   * Same keywords, two different jobs, so two lists.
   */
  it('keeps the constraints a reference is allowed to carry', () => {
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: {
          shipsTo: { $ref: '#/$defs/Address', additionalProperties: false, minProperties: 1, maxProperties: 3, description: 'd' },
        },
        $defs: { Address: { type: 'object', properties: { street: { type: 'string' } } } },
      }),
    );

    expect(result.current.exportSchema()![0].properties!.shipsTo).toEqual({
      $ref: '#/$defs/Address',
      additionalProperties: false,
      minProperties: 1,
      maxProperties: 3,
      description: 'd',
    });
  });

  it('still writes an object definition as an object, with its properties', () => {
    const { result } = renderHook(() =>
      useSchemaDesigner({
        ...schemaWithScalarDef,
        properties: { shipsTo: { $ref: '#/$defs/Address' } },
        $defs: { Address: { type: 'object', properties: { street: { type: 'string' } }, required: ['street'] } },
      }),
    );

    expect(result.current.exportSchema()![0].$defs!.Address).toEqual({
      type: 'object',
      properties: { street: { type: 'string' } },
      required: ['street'],
    });
  });
});

/**
 * A subschema branch is part of the schema, so the export path has to treat it as one.
 *
 * Sanitization and reference discovery both walked `items` and `properties` and nothing
 * else, so a class a branch pointed at was never emitted into `$defs` and the pointer
 * resolved to nothing, and a designer-internal key written into a branch went out as
 * written. The designer's route is the `contains` builder, covered below; the `oneOf`
 * case is here because a saved schema can carry one, and the walk should not depend on
 * which editors are wired up.
 */
describe('useSchemaDesigner composition branches', () => {
  const schemaWithComposition = {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    $id: 'Invoice',
    'x-aws-idp-document-type': 'Invoice',
    type: 'object',
    properties: {
      payer: {
        oneOf: [
          { type: 'string', schemaId: 0 },
          { $ref: '#/$defs/Address', schemaId: 1 },
        ],
      },
    },
    $defs: { Address: { type: 'object', properties: { street: { type: 'string' } } } },
  };

  it('exports the branches without the designer-internal list key', () => {
    const { result } = renderHook(() => useSchemaDesigner(schemaWithComposition));

    const exported = result.current.exportSchema();

    expect(exported![0].properties!.payer).toEqual({
      oneOf: [{ type: 'string' }, { $ref: '#/$defs/Address' }],
    });
  });

  it('emits a class a branch references into $defs', () => {
    const { result } = renderHook(() => useSchemaDesigner(schemaWithComposition));

    const exported = result.current.exportSchema();

    expect(Object.keys(exported![0].$defs || {})).toContain('Address');
  });

  it('emits a class the contains builder references into $defs', () => {
    // The reachable case: `ArrayConstraints` → `ContainsSchemaBuilder` points `contains` at
    // a shared class, and nothing walked `contains`, so the pointer was published with its
    // target missing.
    const { result } = renderHook(() =>
      useSchemaDesigner({
        $schema: 'https://json-schema.org/draft/2020-12/schema',
        $id: 'Invoice',
        'x-aws-idp-document-type': 'Invoice',
        type: 'object',
        properties: { rows: { type: 'array', contains: { $ref: '#/$defs/Paid' } } },
        $defs: { Paid: { type: 'object', properties: { status: { const: 'PAID' } } } },
      }),
    );

    const exported = result.current.exportSchema();

    expect(exported![0].properties!.rows).toEqual({ type: 'array', contains: { $ref: '#/$defs/Paid' } });
    expect(Object.keys(exported![0].$defs || {})).toContain('Paid');
  });
});

describe('useSchemaDesigner keeps a rule marked as reviewed', () => {
  it('x-aws-idp-specificity-reviewed survives load, an edit elsewhere, and export', () => {
    const mark = { name: 'balance_dated', description: 'Is the statement dated 10/31/2024?' };
    const policyClass = {
      $schema: 'https://json-schema.org/draft/2020-12/schema',
      $id: 'statement_checks',
      'x-aws-idp-policy-type': 'statement_checks',
      type: 'object',
      rule_properties: {
        balance_dated: { type: 'string', description: mark.description, 'x-aws-idp-specificity-reviewed': mark },
        other_rule: { type: 'string', description: 'Is B true?' },
      },
    };
    const { result } = renderHook(() => useSchemaDesigner([policyClass], true));
    const classId = result.current.classes[0].id;
    act(() => {
      result.current.updateAttribute(classId, 'other_rule', { description: 'Is B still true?' });
    });

    const exported = result.current.exportSchema();
    const cls = exported!.find((c) => c.$id === 'statement_checks') as Record<string, unknown>;
    const rules = cls.rule_properties as Record<string, Record<string, unknown>>;
    expect(rules.balance_dated['x-aws-idp-specificity-reviewed']).toEqual(mark);
    expect(rules.other_rule['x-aws-idp-specificity-reviewed']).toBeUndefined();
  });

  it('a mark set through updateAttribute is exported with the rule', () => {
    const policyClass = {
      $id: 'statement_checks',
      'x-aws-idp-policy-type': 'statement_checks',
      type: 'object',
      rule_properties: { balance_dated: { type: 'string', description: 'Q?' } },
    };
    const { result } = renderHook(() => useSchemaDesigner([policyClass], true));
    const classId = result.current.classes[0].id;
    act(() => {
      result.current.updateAttribute(classId, 'balance_dated', {
        'x-aws-idp-specificity-reviewed': { name: 'balance_dated', description: 'Q?' },
      });
    });
    const exported = result.current.exportSchema();
    const rules = (exported![0] as Record<string, unknown>).rule_properties as Record<string, Record<string, unknown>>;
    expect(rules.balance_dated['x-aws-idp-specificity-reviewed']).toEqual({ name: 'balance_dated', description: 'Q?' });
  });
});
