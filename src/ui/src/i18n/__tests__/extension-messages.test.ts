// @vitest-environment node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The bundled extensions' own text is catalogued and translated with the UI's (issue #2267).
 *
 * An extension's page is a bundle of its own and cannot read the UI's catalogs, so its English
 * is declared in `feature-platform/<extension>/feature-ui/src/messages.ts` and
 * `make ui-i18n-extensions` writes it twice: into `extension-messages.generated.ts`, which the
 * extraction reads, and with its translations into the extension's `i18n.generated.ts`, which
 * its bundle carries with a small formatter. These tests hold both files to what the target
 * writes, and the formatter to what react-intl shows for the same message in each language.
 */

import { readFileSync } from 'node:fs';
import { IntlMessageFormat } from 'intl-messageformat';
import { parse, TYPE, type MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { describe, expect, it } from 'vitest';

import { collect, MIRROR, renderAll } from '../../../scripts/i18n/extension-messages.mjs';
import { sourceHash } from '../../../scripts/i18n/catalog.mjs';
import en from '../en.json';
import frCA from '../fr-CA.json';

/**
 * Each extension's generated module, through the alias only Vitest defines (see
 * src/test-utils/feature-platform.d.ts). Listed by name so that the last test fails when an
 * extension gains a messages.ts without being listed here.
 */
import * as docsByStatus from '@feature-platform/sample-feature/feature-ui/src/i18n.generated';

const MODULES: Record<string, typeof docsByStatus> = {
  'sample-feature': docsByStatus,
};

type Catalog = Record<string, { defaultMessage?: string; message?: string; sourceHash?: string }>;
const english = en as Catalog;
const french = frCA as Catalog;

type Value = string | number | ((chunks: unknown[], key?: string) => string);

/** The values that reach every branch of a message: each plural at 0, 1 and 2, each select key. */
function sampleValues(elements: MessageFormatElement[]): Record<string, Value>[] {
  const base: Record<string, Value> = {};
  const choices: Array<[string, Value[]]> = [];
  const walk = (nodes: MessageFormatElement[]) => {
    for (const node of nodes) {
      if (node.type === TYPE.argument) base[node.value] ??= `«${node.value}»`;
      if (node.type === TYPE.plural) {
        base[node.value] = 1;
        choices.push([
          node.value,
          [
            0,
            1,
            2,
            ...Object.keys(node.options)
              .filter((k) => k.startsWith('='))
              .map((k) => Number(k.slice(1))),
          ],
        ]);
      }
      if (node.type === TYPE.select) {
        base[node.value] ??= 'other';
        choices.push([node.value, Object.keys(node.options)]);
      }
      if (node.type === TYPE.tag) base[node.value] = (chunks: unknown[]) => `<${node.value}>${chunks.join('')}</${node.value}>`;
      if (node.type === TYPE.plural || node.type === TYPE.select) Object.values(node.options).forEach((o) => walk(o.value));
      if (node.type === TYPE.tag) walk(node.children);
    }
  };
  walk(elements);
  return [base, ...choices.flatMap(([name, values]) => values.map((v) => ({ ...base, [name]: v })))];
}

/** What react-intl's formatter shows for `source` in `locale`, tags as `<b>…</b>`. */
const expected = (source: string, locale: string, values: Record<string, Value>): string => {
  const parts = new IntlMessageFormat(source, locale).format(values as Record<string, string>);
  return Array.isArray(parts) ? parts.join('') : String(parts);
};

describe("the bundled extensions' messages", () => {
  it('are what make ui-i18n-extensions writes from each messages.ts and the catalogs', async () => {
    const outputs = await renderAll();
    expect(outputs.length).toBeGreaterThan(1);
    for (const [path, text] of outputs) {
      expect(readFileSync(path, 'utf8'), `${path}: run make ui-i18n-extensions`).toBe(text);
    }
  });

  it('are all in en.json with the same English', () => {
    const wrong = collect()
      .flatMap((extension) => extension.messages)
      .filter((m) => english[m.id]?.defaultMessage !== m.defaultMessage)
      .map((m) => m.id);
    expect(wrong, `run make ui-i18n-extensions (it re-extracts ${MIRROR})`).toEqual([]);
  });

  it('format in English and French (Canada) as react-intl formats the same message', () => {
    let checked = 0;
    for (const extension of collect()) {
      const module = MODULES[extension.name];
      for (const message of extension.messages) {
        const translation = french[message.id];
        const current = translation?.message && translation.sourceHash === sourceHash(message.defaultMessage);
        for (const [locale, source, shownIn] of [
          ['en', message.defaultMessage, 'en'],
          ['fr-CA', current ? (translation.message as string) : message.defaultMessage, current ? 'fr-CA' : 'en'],
        ] as const) {
          for (const values of sampleValues(parse(source))) {
            const text = module.createText(locale).rich(message, values as Parameters<ReturnType<typeof module.createText>['rich']>[1]);
            expect(text.join(''), `${message.id} in ${locale}`).toBe(expected(source, shownIn, values));
            checked++;
          }
        }
      }
    }
    expect(checked).toBeGreaterThan(0);
  });

  it('are listed here for every extension that has a messages.ts', () => {
    expect(Object.keys(MODULES).sort()).toEqual(collect().map((extension) => extension.name));
  });
});

describe("an extension's formatter", () => {
  const { createText } = docsByStatus;
  const message = { id: 'test.only', defaultMessage: 'Not in any catalog', description: '' };

  it('shows the English for a language it has no catalog for, an older host and a message its catalog lacks', () => {
    for (const locale of ['ko', 'en-XA', 'de', undefined]) {
      expect(createText(locale).t(message)).toBe('Not in any catalog');
    }
  });

  it("writes numbers and dates as toLocaleString and toFixed did, in English, and in the language's own way in French", () => {
    const at = new Date(Date.UTC(2026, 11, 29, 17, 40, 5));
    expect(createText('en').date(at)).toBe(at.toLocaleString());
    expect(createText('en').number(1234.5)).toBe((1234.5).toLocaleString());
    expect(createText('en').fixed(1234.567, 2)).toBe('1234.57');
    expect(createText('fr-CA').fixed(1234.567, 2)).toBe('1234,57');
    expect(createText('fr-CA').number(1234.5)).toBe((1234.5).toLocaleString('fr-CA'));
    expect(createText('fr-CA').date(at)).toBe(at.toLocaleString('fr-CA'));
  });
});
