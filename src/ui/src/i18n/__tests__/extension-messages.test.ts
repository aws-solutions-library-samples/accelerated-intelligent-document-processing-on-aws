// @vitest-environment node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The bundled extensions' own text is catalogued and translated with the UI's (issue #2267).
 *
 * An extension's page is a bundle of its own and cannot read the UI's catalogs, so its English
 * is declared with `defineMessages` in the files of `feature-platform/<extension>/feature-ui/src` and
 * `make ui-i18n-extensions` writes it twice: into `extension-messages.generated.ts`, which the
 * extraction reads, and with its translations into the extension's `i18n.generated.ts`, which
 * its bundle carries with a small formatter. These tests hold both files to what the target
 * writes, and the formatter to what react-intl shows for the same message in each language.
 */

import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { IntlMessageFormat } from 'intl-messageformat';
import { parse, TYPE, type MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { collect, compileExtension, MIRROR, renderAll, renderModule } from '../../../scripts/i18n/extension-messages.mjs';
import { sourceHash } from '../../../scripts/i18n/catalog.mjs';
import en from '../en.json';
import frCA from '../fr-CA.json';
import ko from '../ko.json';

/**
 * Each extension's generated module, through the alias only Vitest defines (see
 * src/test-utils/feature-platform.d.ts). Listed by name so that a test fails when an
 * extension gains messages without being listed here.
 */
import * as docsByStatus from '@feature-platform/sample-feature/feature-ui/src/i18n.generated';
import * as sampleHealthInsuranceReview from '@feature-platform/sample-health-insurance-review/feature-ui/src/i18n.generated';
import * as confbenchTestset from '@feature-platform/confbench-testset/feature-ui/src/i18n.generated';
import * as decisionModelDecider from '@feature-platform/decision-model-decider/feature-ui/src/i18n.generated';
import * as idpDataGenerator from '@feature-platform/idp-data-generator/feature-ui/src/i18n.generated';
import * as piiAnonymizer from '@feature-platform/pii-anonymizer/feature-ui/src/i18n.generated';

type TextModule = typeof docsByStatus;

const MODULES: Record<string, TextModule> = {
  'confbench-testset': confbenchTestset,
  'decision-model-decider': decisionModelDecider,
  'idp-data-generator': idpDataGenerator,
  'pii-anonymizer': piiAnonymizer,
  'sample-feature': docsByStatus,
  'sample-health-insurance-review': sampleHealthInsuranceReview,
};

type Catalog = Record<string, { defaultMessage?: string; message?: string; sourceHash?: string }>;
const english = en as Catalog;
const french = frCA as Catalog;
const korean = ko as Catalog;

type Value = string | number | ((chunks: unknown[], key?: string) => string);
type RichValues = Parameters<ReturnType<TextModule['createText']>['rich']>[1];

/** The values that reach every branch of a message: each plural at 0, 1, 2 and 1,346, each select key. */
function sampleValues(elements: MessageFormatElement[]): Record<string, Value>[] {
  const base: Record<string, Value> = {};
  const choices: Array<[string, Value[]]> = [];
  const walk = (nodes: MessageFormatElement[]) => {
    for (const node of nodes) {
      if (node.type === TYPE.argument) base[node.value] ??= `«${node.value}»`;
      if (node.type === TYPE.number) base[node.value] = 1346.5;
      if (node.type === TYPE.plural) {
        base[node.value] = 1;
        const exact = Object.keys(node.options)
          .filter((k) => k.startsWith('='))
          .map((k) => Number(k.slice(1)));
        choices.push([node.value, [0, 1, 2, 1346, ...exact]]);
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
  it('are what make ui-i18n-extensions writes from the defineMessages calls and the catalogs', async () => {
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

  it('format in English, French (Canada) and Korean as react-intl formats the same message', () => {
    let checked = 0;
    for (const extension of collect()) {
      const module = MODULES[extension.name];
      for (const message of extension.messages) {
        const hash = sourceHash(message.defaultMessage);
        const translation = french[message.id];
        const current = translation?.message && translation.sourceHash === hash;
        const koTranslation = korean[message.id];
        const koCurrent = koTranslation?.message && koTranslation.sourceHash === hash;
        for (const [locale, source, shownIn] of [
          ['en', message.defaultMessage, 'en'],
          ['fr-CA', current ? (translation.message as string) : message.defaultMessage, current ? 'fr-CA' : 'en'],
          ['ko', koCurrent ? (koTranslation.message as string) : message.defaultMessage, koCurrent ? 'ko' : 'en'],
        ] as const) {
          for (const values of sampleValues(parse(source))) {
            const text = module.createText(locale).rich(message, values as RichValues);
            expect(text.join(''), `${message.id} in ${locale}`).toBe(expected(source, shownIn, values));
            checked++;
          }
        }
      }
    }
    expect(checked).toBeGreaterThan(0);
  });

  it('are listed here for every extension that declares messages', () => {
    expect(Object.keys(MODULES).sort()).toEqual(collect().map((extension) => extension.name));
  });
});

/**
 * The formatter every generated module carries, written by the generator for a fixture
 * extension whose catalogs this test controls: a plural with and without French, a stale
 * French entry, a tag, a select and a number.
 */
describe("the formatter an extension's bundle carries", () => {
  const fixture = {
    variants: {
      id: 'extensions.fixture.variants',
      defaultMessage: '{count, plural, one {# variant} other {# variants}}',
      description: 'x',
    },
    documents: {
      id: 'extensions.fixture.documents',
      defaultMessage: '{count, plural, one {# document} other {# documents}}',
      description: 'x',
    },
    stale: { id: 'extensions.fixture.stale', defaultMessage: 'Refresh', description: 'x' },
    open: { id: 'extensions.fixture.open', defaultMessage: 'Open <b>Test Studio</b> now', description: 'x' },
    kind: { id: 'extensions.fixture.kind', defaultMessage: '{kind, select, clean {Clean} other {Other}}', description: 'x' },
    size: { id: 'extensions.fixture.size', defaultMessage: '{size, number} bytes', description: 'x' },
  };
  const translations = {
    'fr-CA': {
      [fixture.documents.id]: {
        message: '{count, plural, one {# document} other {# documents}} (FR)',
        sourceHash: sourceHash(fixture.documents.defaultMessage),
      },
      [fixture.stale.id]: { message: 'Actualiser', sourceHash: '0000000000000000' },
      [fixture.open.id]: { message: 'Ouvrez <b>Studio de test</b> maintenant', sourceHash: sourceHash(fixture.open.defaultMessage) },
      [fixture.size.id]: { message: '{size, number} octets', sourceHash: sourceHash(fixture.size.defaultMessage) },
    },
  };
  let directory = '';
  let module: TextModule;

  beforeAll(async () => {
    directory = mkdtempSync(join(tmpdir(), 'extension-text-'));
    const modulePath = join(directory, 'i18n.generated.ts');
    const file = join(directory, 'App.tsx');
    const extension = {
      name: 'fixture',
      featureId: 'fixture',
      prefix: 'extensions.fixture.',
      files: [file],
      modulePath,
      messages: Object.entries(fixture).map(([key, m]) => ({ key, ...m, file })),
    };
    writeFileSync(modulePath, await renderModule(extension, translations));
    module = (await import(/* @vite-ignore */ pathToFileURL(modulePath).href)) as TextModule;
  });

  afterAll(() => rmSync(directory, { recursive: true, force: true }));
  afterEach(() => vi.restoreAllMocks());

  it('shows a message with no French in English, with English plural rules, in French (Canada)', () => {
    const text = module.createText('fr-CA');
    expect(text.t(fixture.variants, { count: 0 })).toBe('0 variants');
    expect(text.t(fixture.variants, { count: 1 })).toBe('1 variant');
    expect(text.t(fixture.documents, { count: 0 })).toBe('0 document (FR)');
  });

  it('shows the English, with English plural rules, for a language it has no catalog for', () => {
    for (const locale of ['ja', 'en-XA', 'de', undefined]) {
      expect(module.createText(locale).t(fixture.variants, { count: 1 })).toBe('1 variant');
      expect(module.createText(locale).t(fixture.variants, { count: 2 })).toBe('2 variants');
    }
  });

  it('picks plurals and formats # in the language of the text it shows: en for English, never the browser default', () => {
    const PluralRules = Intl.PluralRules;
    const asked: Array<string | string[] | undefined> = [];
    vi.spyOn(Intl, 'PluralRules').mockImplementation(function recording(locale?: string | string[], options?: Intl.PluralRulesOptions) {
      asked.push(locale);
      return new PluralRules(locale, options);
    } as unknown as typeof Intl.PluralRules);
    module.createText('fr-CA').t(fixture.variants, { count: 0 });
    module.createText('ja').t(fixture.variants, { count: 1 });
    module.createText('fr-CA').t(fixture.documents, { count: 0 });
    expect(asked).toEqual(['en', 'en', 'fr-CA']);
    expect(module.createText('en').t(fixture.variants, { count: 1346 })).toBe('1,346 variants');
    expect(module.createText('fr-CA').t(fixture.documents, { count: 1346 })).toBe(`1${'\u00a0'}346 documents (FR)`);
  });

  it('leaves out a French entry whose English changed, and words tags, selects and numbers', () => {
    expect(module.createText('fr-CA').t(fixture.stale)).toBe('Refresh');
    const bold = (chunks: unknown[], key: string) => `[${key}:${chunks.join('')}]`;
    expect(module.createText('en').rich(fixture.open, { b: bold }).join('')).toBe('Open [b-1:Test Studio] now');
    expect(module.createText('fr-CA').rich(fixture.open, { b: bold }).join('')).toBe('Ouvrez [b-1:Studio de test] maintenant');
    expect(module.createText('en').t(fixture.kind, { kind: 'clean' })).toBe('Clean');
    expect(module.createText('en').t(fixture.kind, { kind: 'x' })).toBe('Other');
    expect(module.createText('en').t(fixture.size, { size: 1346.5 })).toBe('1,346.5 bytes');
    expect(module.createText('fr-CA').t(fixture.size, { size: 1346.5 })).toBe(`1${'\u00a0'}346,5 octets`);
  });

  it("writes numbers and dates as toLocaleString and toFixed did, in English, and in the language's own way in French", () => {
    const at = new Date(Date.UTC(2026, 11, 29, 17, 40, 5));
    expect(module.createText('en').date(at)).toBe(at.toLocaleString());
    expect(module.createText('en').number(1234.5)).toBe((1234.5).toLocaleString());
    expect(module.createText('en').fixed(1234.567, 2)).toBe('1234.57');
    expect(module.createText('fr-CA').fixed(1234.567, 2)).toBe('1234,57');
    expect(module.createText('fr-CA').number(1234.5)).toBe((1234.5).toLocaleString('fr-CA'));
    expect(module.createText('fr-CA').date(at)).toBe(at.toLocaleString('fr-CA'));
  });

  it('words an error the page threw in the language shown, and shows any other error as it was sent', () => {
    const thrown = new module.WordedError(fixture.variants, { count: 3 });
    expect(thrown.message).toBe('3 variants');
    expect(module.errorText(module.createText('fr-CA'), new module.WordedError(fixture.documents, { count: 2 }))).toBe('2 documents (FR)');
    expect(module.errorText(module.createText('en'), new Error('Sent by the server'))).toBe('Sent by the server');
    expect(module.errorText(module.createText('en'), 'a string')).toBe('a string');
  });
});

describe('a translation the formatter cannot format', () => {
  const message = (key: string, defaultMessage: string) => ({
    key,
    id: `extensions.fixture.${key}`,
    defaultMessage,
    description: 'x',
    file: 'App.tsx',
  });
  const extension = {
    name: 'fixture',
    featureId: 'fixture',
    prefix: 'extensions.fixture.',
    files: ['App.tsx'],
    modulePath: 'i18n.generated.ts',
    messages: [message('share', '{n} done'), message('when', 'Updated {d}')],
  };
  const entry = (m: { id: string; defaultMessage: string }, text: string) => ({
    [m.id]: { message: text, sourceHash: sourceHash(m.defaultMessage) },
  });

  it('is refused for every locale, naming the locale, the message and the kind', () => {
    const [share, when] = extension.messages;
    expect(() => compileExtension(extension, { 'fr-CA': entry(share, '{n, number, percent} terminé') })).toThrow(
      /fr-CA.*extensions\.fixture\.share.*a number with a style \(percent\)/,
    );
    expect(() => compileExtension(extension, { 'fr-CA': entry(when, 'Mis à jour {d, date}') })).toThrow(
      /fr-CA.*extensions\.fixture\.when.*date/,
    );
  });
});
