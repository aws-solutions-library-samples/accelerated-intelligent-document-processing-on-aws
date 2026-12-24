// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The schema-driven structure edits of the ground-truth editor (#1325). What has to hold:
 * a new item or field takes its shape from the class schema, through local `$ref`s;
 * removing an item removes its explainability entry, so the rows after it keep their own
 * confidence and boxes; the list bounds come from `minItems` and `maxItems`; a field is
 * offered only if the schema declares it; and a save check counts only the violations
 * the edits introduced, even when removing a row moves an existing one to another index.
 */

import { describe, expect, it } from 'vitest';

import {
  addField,
  addListItem,
  coerceFilledValues,
  fillNull,
  findClassSchema,
  introducedViolations,
  listEditing,
  missingFields,
  nullFillKind,
  removeListItem,
  schemaAt,
  structureViolations,
} from '../structure-edits';

const INVOICE = {
  $id: 'Invoice',
  'x-aws-idp-document-type': 'Invoice',
  type: 'object',
  $defs: {
    LineItem: {
      type: 'object',
      properties: { Description: { type: 'string' }, Amount: { type: 'number' }, Codes: { type: 'array', items: { type: 'string' } } },
      required: ['Description', 'Amount'],
    },
    Address: { type: 'object', properties: { City: { type: 'string' }, Zip: { type: 'string' } } },
  },
  properties: {
    InvoiceNumber: { type: 'string' },
    Vendor: { $ref: '#/$defs/Address' },
    LineItems: { type: 'array', minItems: 1, maxItems: 3, items: { $ref: '#/$defs/LineItem' } },
    Notes: { type: ['string', 'null'] },
  },
  required: ['InvoiceNumber'],
};
const CONFIG = { classes: [{ $id: 'Other', type: 'object', properties: {} }, INVOICE] };

const section = () => ({
  document_class: { type: 'Invoice' },
  inference_result: {
    InvoiceNumber: 'INV-1',
    LineItems: [
      { Description: 'A', Amount: 1, Codes: [] },
      { Description: 'B', Amount: 2, Codes: [] },
    ],
  },
  explainability_info: [
    {
      InvoiceNumber: { confidence: 0.9 },
      LineItems: [{ Description: { confidence: 0.1 } }, { Description: { confidence: 0.2 } }],
    },
  ],
});

describe('structure edits', () => {
  it('finds the class schema by name, then case-insensitively', () => {
    expect(findClassSchema(CONFIG, 'Invoice')).toBe(INVOICE);
    expect(findClassSchema(CONFIG, 'invoice')).toBe(INVOICE);
    expect(findClassSchema(CONFIG, 'Receipt')).toBeNull();
    expect(findClassSchema(null, 'Invoice')).toBeNull();
  });

  it('resolves the schema at a value path through $ref', () => {
    expect(schemaAt(INVOICE, ['LineItems', 0, 'Amount'])).toEqual({ type: 'number' });
    expect(schemaAt(INVOICE, ['Vendor', 'City'])).toEqual({ type: 'string' });
    expect(schemaAt(INVOICE, ['Unknown'])).toBeNull();
  });

  it('appends an item shaped by the item schema, every value empty', () => {
    const next = addListItem(section(), INVOICE, ['LineItems']);
    const items = (next.inference_result as { LineItems: unknown[] }).LineItems;
    expect(items).toHaveLength(3);
    expect(items[2]).toEqual({ Description: null, Amount: null, Codes: [] });
  });

  it('removes an item and its explainability entry, so later rows keep their own confidence', () => {
    const next = removeListItem(section(), ['LineItems'], 0);
    expect((next.inference_result as { LineItems: unknown[] }).LineItems).toEqual([{ Description: 'B', Amount: 2, Codes: [] }]);
    const explained = (next.explainability_info as Record<string, unknown>[])[0] as { LineItems: unknown[] };
    expect(explained.LineItems).toEqual([{ Description: { confidence: 0.2 } }]);
  });

  it('bounds a list by minItems and maxItems, and offers nothing for a list the schema does not describe', () => {
    expect(listEditing(INVOICE, ['LineItems'], 1)).toEqual({ canAdd: true, canRemove: false, min: 1, max: 3 });
    expect(listEditing(INVOICE, ['LineItems'], 3)).toMatchObject({ canAdd: false, canRemove: true });
    expect(listEditing(INVOICE, ['LineItems', 0, 'Codes'], 0)).toMatchObject({ canAdd: true, canRemove: false });
    expect(listEditing(INVOICE, ['Undeclared'], 2)).toBeNull();
  });

  it('offers only the schema fields the object lacks, and adds one empty', () => {
    const data = section();
    expect(missingFields(INVOICE, [], data.inference_result)).toEqual(['Vendor', 'Notes']);
    expect(missingFields(INVOICE, ['LineItems', 0], data.inference_result.LineItems[0])).toEqual([]);
    const withVendor = addField(data, INVOICE, [], 'Vendor');
    expect((withVendor.inference_result as Record<string, unknown>).Vendor).toEqual({ City: null, Zip: null });
    const withNotes = addField(data, INVOICE, [], 'Notes');
    expect((withNotes.inference_result as Record<string, unknown>).Notes).toBeNull();
  });

  it('fills an empty group or list from the schema', () => {
    const data = { inference_result: { InvoiceNumber: 'X', Vendor: null, LineItems: null } };
    expect(nullFillKind(INVOICE, ['Vendor'])).toBe('object');
    expect(nullFillKind(INVOICE, ['LineItems'])).toBe('list');
    expect(nullFillKind(INVOICE, ['InvoiceNumber'])).toBeNull();
    const filled = fillNull(fillNull(data, INVOICE, ['Vendor']), INVOICE, ['LineItems']).inference_result as Record<string, unknown>;
    expect(filled.Vendor).toEqual({ City: null, Zip: null });
    expect(filled.LineItems).toEqual([{ Description: null, Amount: null, Codes: [] }]);
  });

  it('reports minItems, maxItems and required violations', () => {
    const bad = {
      LineItems: [{ Description: 'A' }, { Description: 'B', Amount: 1 }, { Description: 'C', Amount: 1 }, { Description: 'D', Amount: 1 }],
    };
    expect(structureViolations(INVOICE, bad)).toEqual([
      { kind: 'required', path: '', field: 'InvoiceNumber' },
      { kind: 'maxItems', path: 'LineItems', limit: 3 },
      { kind: 'required', path: 'LineItems[0]', field: 'Amount' },
    ]);
    expect(structureViolations(INVOICE, { InvoiceNumber: 'X', LineItems: [] })).toEqual([
      { kind: 'minItems', path: 'LineItems', limit: 1 },
    ]);
  });

  it('counts only the violations an edit introduced, through an index shift', () => {
    const before = {
      InvoiceNumber: 'X',
      LineItems: [{ Description: 'A', Amount: 1 }, { Description: 'B' }],
    };
    // Removing row 0 moves row 1's existing problem to index 0: not new.
    const shifted = { InvoiceNumber: 'X', LineItems: [{ Description: 'B' }] };
    expect(introducedViolations(INVOICE, before, shifted)).toEqual([]);
    // Emptying the list below minItems, and dropping a required field, are new.
    expect(introducedViolations(INVOICE, before, { LineItems: [] })).toEqual([
      { kind: 'required', path: '', field: 'InvoiceNumber' },
      { kind: 'minItems', path: 'LineItems', limit: 1 },
    ]);
  });

  it('drops the confidence entry of a field it adds or fills, since a person types its value', () => {
    const data = {
      inference_result: { InvoiceNumber: 'X', Vendor: null },
      explainability_info: [{ InvoiceNumber: { confidence: 0.9 }, Vendor: { confidence: 0.4 }, Notes: { confidence: 0.99 } }],
    };
    const added = addField(data, INVOICE, [], 'Notes');
    expect((added.explainability_info as Record<string, unknown>[])[0]).toEqual({
      InvoiceNumber: { confidence: 0.9 },
      Vendor: { confidence: 0.4 },
    });
    const filled = fillNull(data, INVOICE, ['Vendor']);
    expect((filled.explainability_info as Record<string, unknown>[])[0]).not.toHaveProperty('Vendor');
    expect((filled.explainability_info as Record<string, unknown>[])[0]).toHaveProperty('Notes');
  });

  it('gives text typed into number fields its type, also in a row added after one was removed', () => {
    const before = {
      InvoiceNumber: '7',
      LineItems: [
        { Description: 'A', Amount: 1 },
        { Description: 'B', Amount: 2 },
      ],
    };
    // Row 0 removed and a row added: the new row takes index 1, whose loaded Amount was 2.
    const after = {
      InvoiceNumber: '7',
      LineItems: [
        { Description: 'B', Amount: 2 },
        { Description: '12', Amount: '12.50' },
      ],
    };
    expect(coerceFilledValues(INVOICE, before, after)).toEqual({
      InvoiceNumber: '7',
      LineItems: [
        { Description: 'B', Amount: 2 },
        { Description: '12', Amount: 12.5 },
      ],
    });
    // Text that does not read as a number, and text the labels already held, are kept.
    const odd = { LineItems: [{ Description: 'A', Amount: '1,200' }] };
    expect(coerceFilledValues(INVOICE, odd, odd)).toEqual(odd);
    expect(coerceFilledValues(INVOICE, {}, { LineItems: [{ Amount: 'n/a' }] })).toEqual({ LineItems: [{ Amount: 'n/a' }] });
  });

  it('starts a nested list with as many empty items as its minItems asks for', () => {
    const schema = {
      type: 'object',
      properties: {
        Rows: {
          type: 'array',
          items: { type: 'object', properties: { Tags: { type: 'array', minItems: 2, items: { type: 'string' } } } },
        },
      },
    };
    const next = addListItem({ inference_result: { Rows: [] } }, schema, ['Rows']);
    expect(next.inference_result).toEqual({ Rows: [{ Tags: [null, null] }] });
    expect(introducedViolations(schema, { Rows: [] }, next.inference_result)).toEqual([]);
  });
});
