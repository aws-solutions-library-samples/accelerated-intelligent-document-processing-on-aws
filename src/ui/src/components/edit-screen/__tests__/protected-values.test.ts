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

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  applyRevealedEdits,
  containsToken,
  leafChanges,
  restoredSpellings,
  StructuralEditError,
  TOKEN_SOURCE,
  UnrecognisedTokenError,
} from '../protected-values';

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

  it('refuses a row added to or removed from a list of tokenized values', async () => {
    const protect = vi.fn();
    const added = structuredClone(revealed);
    added.inference_result.rows.push({ payee: 'Ann Lee' });
    await expect(applyRevealedEdits(tokenized, revealed, added, protect)).rejects.toBeInstanceOf(StructuralEditError);
    const removed = structuredClone(revealed);
    removed.inference_result.rows = [];
    await expect(applyRevealedEdits(tokenized, revealed, removed, protect)).rejects.toBeInstanceOf(StructuralEditError);
    expect(protect).not.toHaveBeenCalled();
  });

  it('refuses replacing a tokenized value with an object', async () => {
    const after = structuredClone(revealed) as unknown as { inference_result: Record<string, unknown> };
    after.inference_result.name = { first: 'Jane' };
    await expect(applyRevealedEdits(tokenized, revealed, after, vi.fn())).rejects.toBeInstanceOf(StructuralEditError);
  });

  it('still writes a row added to a list that holds no token', async () => {
    const base = { inference_result: { items: [{ sku: 'A1' }] } };
    const after = { inference_result: { items: [{ sku: 'A1' }, { sku: 'B2' }] } };
    const next = await applyRevealedEdits(base, base, after, vi.fn());
    expect(next).toEqual(after);
  });

  it('keeps the tokens of a mixed field when only the text around them changed', async () => {
    const mixed = { note: 'Paid [PII_NAME_0001] on account [PII_ACCOUNT_0001].' };
    const shown = { note: 'Paid Jane Smith on account 12345678.' };
    const after = { note: 'Paid Jane Smith in full on account 12345678.' };
    const protect = vi.fn();
    const next = await applyRevealedEdits(mixed, shown, after, protect);
    expect(next).toEqual({ note: 'Paid [PII_NAME_0001] in full on account [PII_ACCOUNT_0001].' });
    expect(protect).not.toHaveBeenCalled();
  });

  it('tokenizes a mixed field whole when a restored spelling also appears in new text', async () => {
    const mixed = { note: 'Patient [PII_NAME_0001] of 1 Main St' };
    const shown = { note: 'Patient Al of 1 Main St' };
    const after = { note: 'Patient Al of 1 Main St, Alberta' };
    const protect = vi.fn().mockResolvedValue(['[PII_NAME_0009]']);
    const next = await applyRevealedEdits(mixed, shown, after, protect);
    expect(next).toEqual({ note: '[PII_NAME_0009]' });
    expect(JSON.stringify(next)).not.toContain('berta');
  });

  it('tokenizes a mixed field whole when a restored value in it was edited', async () => {
    const mixed = { note: 'Paid [PII_NAME_0001] on account [PII_ACCOUNT_0001].' };
    const shown = { note: 'Paid Jane Smith on account 12345678.' };
    const after = { note: 'Paid Janet Smith on account 12345678.' };
    const protect = vi.fn().mockResolvedValue(['[PII_NAME_0009]']);
    const next = await applyRevealedEdits(mixed, shown, after, protect);
    expect(protect).toHaveBeenCalledWith([{ value: 'Paid Janet Smith on account 12345678.', previous: '[PII_NAME_0001]' }]);
    expect(next).toEqual({ note: '[PII_NAME_0009]' });
  });

  it('propagates a server failure instead of saving the real value', async () => {
    const after = structuredClone(revealed);
    after.inference_result.name = 'Janet Smith';
    const protect = vi.fn().mockRejectedValue(new Error('denied'));
    await expect(applyRevealedEdits(tokenized, revealed, after, protect)).rejects.toThrow('denied');
  });
});

describe('restoredSpellings', () => {
  it('maps each restored spelling to its token', () => {
    expect(restoredSpellings('To [PII_NAME_0001], [PII_CITY_0001]', 'To Jane Smith, Springfield')).toEqual(
      new Map([
        ['Jane Smith', '[PII_NAME_0001]'],
        ['Springfield', '[PII_CITY_0001]'],
      ]),
    );
  });

  it('is null when the texts do not align', () => {
    expect(restoredSpellings('To [PII_NAME_0001].', 'From Jane.')).toBeNull();
  });
});

describe('the token grammar', () => {
  it('is the tokenizer TOKEN_RE, without its capture groups', () => {
    const repoRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../../..');
    const vault = readFileSync(resolve(repoRoot, 'feature-platform/pii-anonymizer/tokenizer/pii_tokenize/vault.py'), 'utf8');
    const python = /^TOKEN_RE = re\.compile\(r"(.+)"\)$/m.exec(vault)?.[1];
    expect(python).toBeTruthy();
    // Python groups capture the type and number; the UI needs only the match.
    expect(python?.replace(/(?<!\\)[()]/g, '')).toBe(TOKEN_SOURCE);
  });

  it('refuses an edit where the server restored a value the view does not see as a token', async () => {
    const held = { note: '[PII_NAME_00000000001]' };
    const shown = { note: 'Jane Smith' };
    const after = { note: 'Janet Smith' };
    await expect(applyRevealedEdits(held, shown, after, vi.fn())).rejects.toBeInstanceOf(UnrecognisedTokenError);
  });
});
