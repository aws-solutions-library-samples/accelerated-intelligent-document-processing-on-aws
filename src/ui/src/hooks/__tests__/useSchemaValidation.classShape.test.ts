// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The class-shape check behind the schema builder's Save gate.
 *
 * Two properties are pinned here:
 *
 * 1. It runs where string evaluation is refused. The Web UI's CSP has no
 *    `'unsafe-eval'`, so `new Function` and `eval` throw in the browser. The
 *    hook is exercised with both replaced by functions that throw, which is
 *    what a CSP-enforcing browser does; an Ajv-compiled validator fails this.
 * 2. It answers exactly what Ajv answers for the equivalent JSON Schema. Ajv
 *    still runs here (the test environment allows `new Function`), so it is the
 *    reference rather than a hand-written expectation.
 */

import { renderHook } from '@testing-library/react';
import Ajv from 'ajv';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useSchemaValidation, validateClassShape } from '../useSchemaValidation';

const REFERENCE_SCHEMA = {
  type: 'object',
  properties: {
    name: { type: 'string' },
    description: { type: 'string' },
    attributes: { type: 'object', properties: {}, additionalProperties: true },
  },
  required: ['name', 'attributes'],
  additionalProperties: true,
};

const INPUTS: unknown[] = [
  null,
  undefined,
  [],
  'class',
  7,
  true,
  {},
  { name: 'A' },
  { attributes: {} },
  { name: 1, attributes: {} },
  { name: 'A', attributes: [] },
  { name: 'A', attributes: null },
  { name: 'A', attributes: 'x' },
  { name: 'A', attributes: {}, description: 3 },
  { name: 'A', attributes: {}, description: null },
  { description: 2, attributes: 'q' },
  { name: null },
  { name: 'A', attributes: {}, description: 'd', extra: 1 },
  { name: 'A', attributes: { properties: { x: { type: 'string' } } } },
];

const ajvErrors = (data: unknown) => {
  const ajv = new Ajv({ allErrors: true, strict: false }); // nosemgrep: javascript.ajv.security.audit.ajv-allerrors-true.ajv-allerrors-true - test reference only
  const validate = ajv.compile(REFERENCE_SCHEMA);
  validate(data);
  return (validate.errors ?? []).map((e) => ({ path: e.instancePath || '/', message: e.message, keyword: e.keyword }));
};

const sortErrors = (errors: Array<{ path: string; message?: string; keyword?: string }>) =>
  [...errors].map((e) => JSON.stringify([e.path, e.keyword, e.message])).sort();

describe('class shape check', () => {
  it('covers inputs that are valid and inputs that are not', () => {
    // Without both kinds the comparison below could pass by agreeing on one answer.
    const verdicts = new Set(INPUTS.map((d) => ajvErrors(d).length === 0));
    expect(verdicts).toEqual(new Set([true, false]));
  });

  it.each(INPUTS.map((d) => [JSON.stringify(d) ?? 'undefined', d]))('matches Ajv for %s', (_label, data) => {
    expect(sortErrors(validateClassShape(data))).toEqual(sortErrors(ajvErrors(data)));
  });
});

describe('the hook under a policy that refuses string evaluation', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const refuse = () => {
    throw new EvalError('Refused to evaluate a string as JavaScript');
  };

  it('accepts a valid class and rejects an invalid one without evaluating strings', () => {
    vi.stubGlobal('Function', refuse);
    vi.stubGlobal('eval', refuse);
    const { result } = renderHook(() => useSchemaValidation());

    const good = result.current.validateSchema({ name: 'Invoice', attributes: { properties: {} } });
    expect(good).toEqual({ valid: true, errors: [] });

    const bad = result.current.validateSchema({ name: 'Invoice' });
    expect(bad.valid).toBe(false);
    expect(bad.errors).toContainEqual({ path: '/', message: "must have required property 'attributes'", keyword: 'required' });
  });
});
