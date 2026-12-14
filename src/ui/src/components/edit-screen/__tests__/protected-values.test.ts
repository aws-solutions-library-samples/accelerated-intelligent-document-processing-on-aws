// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What reaches the saved working copy from the "Show real values" view: tokens for
 * fields that held a token, edited values as they are for fields that did not, and
 * never a real value in a tokenized field.
 */
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));

import { applyRevealedEdits, containsToken, leafChanges } from '../protected-values';

const tokenized = {
  inference_result: {
    name: '[PII_NAME_0001]',
    address: { City: '[PII_CITY_0001]', Zip: '[PII_ZIP_0001]' },
    total: '42.00',
    rows: [{ payee: '[PII_NAME_0002]' }],
  },
};
const revealed = {
  inference_result: {
    name: 'Jane Smith',
    address: { City: 'Springfield', Zip: '62704' },
    total: '42.00',
    rows: [{ payee: 'Tom Reed' }],
  },
};

describe('containsToken', () => {
  it('finds a token anywhere in the tree', () => {
    expect(containsToken(tokenized)).toBe(true);
    expect(containsToken(revealed)).toBe(false);
    expect(containsToken({ note: 'see PII_NAME_0001' })).toBe(false);
  });
});

describe('leafChanges', () => {
  it('lists only the leaves that differ, by path', () => {
    const after = structuredClone(revealed);
    after.inference_result.address.City = 'Shelbyville';
    after.inference_result.rows[0].payee = 'Thomas Reed';
    expect(leafChanges(revealed, after)).toEqual([
      { path: ['inference_result', 'address', 'City'], value: 'Shelbyville' },
      { path: ['inference_result', 'rows', 0, 'payee'], value: 'Thomas Reed' },
    ]);
  });
});

describe('applyRevealedEdits', () => {
  it('writes a token into a tokenized field and the value into any other', async () => {
    const after = structuredClone(revealed);
    after.inference_result.name = 'Janet Smith';
    after.inference_result.total = '43.00';
    const protect = vi.fn().mockResolvedValue(['[PII_NAME_0003]']);

    const next = await applyRevealedEdits(tokenized, revealed, after, protect);

    expect(protect).toHaveBeenCalledWith([{ value: 'Janet Smith', previous: '[PII_NAME_0001]' }]);
    expect(next.inference_result).toEqual({ ...tokenized.inference_result, name: '[PII_NAME_0003]', total: '43.00' });
    expect(JSON.stringify(next)).not.toContain('Janet');
    expect(tokenized.inference_result.name).toBe('[PII_NAME_0001]');
  });

  it('calls the server only when a tokenized field changed', async () => {
    const protect = vi.fn();
    const next = await applyRevealedEdits(tokenized, revealed, structuredClone(revealed), protect);
    expect(protect).not.toHaveBeenCalled();
    expect(next).toEqual(tokenized);
  });

  it('propagates a server failure instead of saving the real value', async () => {
    const after = structuredClone(revealed);
    after.inference_result.name = 'Janet Smith';
    const protect = vi.fn().mockRejectedValue(new Error('denied'));
    await expect(applyRevealedEdits(tokenized, revealed, after, protect)).rejects.toThrow('denied');
  });
});
