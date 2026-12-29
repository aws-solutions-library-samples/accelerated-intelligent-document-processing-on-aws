#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Writes the bundled extensions' messages where the UI's translation tools and each
 * extension's bundle read them (issue #2267).
 *
 *   node scripts/i18n/extension-messages.mjs [--check]
 *
 * An extension's page is its own bundle (`feature-platform/<extension>/feature-ui`), which
 * the web UI loads at run time and which cannot read the UI's catalogs
 * (docs/feature-platform-developer-guide.md, "Optional: follow the web UI's language"). Its
 * English is declared as the web UI's is (src/i18n/README.md, "Writing a message"): each file
 * of `feature-ui/src` calls `defineMessages` (from `./i18n.generated`) for the messages it
 * renders, `{ id, defaultMessage, description }` as string literals, ids under
 * `extensions.<featureId in camelCase>.`. This reads every such call, except in `*.generated.ts`
 * and tests, and writes:
 *
 *   - `src/i18n/extension-messages.generated.ts`: every extension's messages as
 *     `defineMessages` calls, so `make ui-i18n-extract` puts them in `en.json` and they are
 *     translated, reviewed and checked like the UI's own messages. Nothing imports it.
 *   - `feature-platform/<extension>/feature-ui/src/i18n.generated.ts`: that extension's
 *     messages parsed for `en` and for each locale whose catalog translates them, and the
 *     formatter its page calls (`createText`). An entry whose English changed after it was
 *     translated, or that would not compile, is left out, so its English shows. The module
 *     imports nothing at run time (one type-only import), so the bundle carries its
 *     translations and node runs it as it is.
 *
 * `make ui-i18n-extensions` runs this, then `make ui-i18n-extract`. `--check` writes nothing
 * and exits 1 when a committed file is not what this would write;
 * `src/i18n/__tests__/extension-messages.test.ts` makes the same comparison in the UI test
 * suite, so a message added to an extension without running the target fails CI.
 *
 * The formatter handles the ICU the extensions use: text, `{argument}`, `{count, number}`,
 * `plural` (with `#`, `=N` and `offset`), `select` and tags such as `<b>...</b>`, and formats a
 * message's plurals and numbers in the language of the text it shows (`en` for English), as
 * react-intl does. A number with a style or skeleton, and a `date` or `time` argument, are
 * refused here: format the value in the code (`createText`'s `number`, `fixed` and `date`) and
 * pass the text.
 */
import { existsSync, readdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { TYPE } from '@formatjs/icu-messageformat-parser';
import prettier from 'prettier';
import ts from 'typescript';

import { compileCatalog, readCatalog, sourceHash } from './catalog.mjs';
import { parseMessage } from './validate-message.mjs';

const UI_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const REPO_ROOT = join(UI_ROOT, '..', '..');
export const FEATURE_PLATFORM = join(REPO_ROOT, 'feature-platform');
export const CATALOG_DIR = join(UI_ROOT, 'src', 'i18n');
export const MIRROR = join(CATALOG_DIR, 'extension-messages.generated.ts');
/** The module each extension's page imports, relative to its `feature-ui/src`. */
export const MODULE_NAME = 'i18n.generated.ts';

const SUPPORTED = new Set([TYPE.literal, TYPE.argument, TYPE.number, TYPE.select, TYPE.plural, TYPE.pound, TYPE.tag]);

const rel = (path) => relative(REPO_ROOT, path);

/** `docs-by-status` → `docsByStatus`. */
export const camelCase = (featureId) => featureId.replace(/[-_]+([a-z0-9])/g, (_, c) => c.toUpperCase());

/** The top-level `featureId:` of a `feature.yaml`, read as the extension's `vite.config.ts` reads it. */
function readFeatureId(manifestPath) {
  const match = readFileSync(manifestPath, 'utf8').match(/^featureId:\s*(.*)$/m);
  const value = match
    ? match[1]
        .replace(/\s+#.*$/, '')
        .trim()
        .replace(/^(['"])(.*)\1$/, '$2')
    : '';
  if (!value) throw new Error(`${rel(manifestPath)} has no top-level featureId`);
  return value;
}

/** An extension page's source files under `dir`, sorted: not tests, declarations or generated modules. */
function sourceFiles(dir) {
  return readdirSync(dir, { withFileTypes: true })
    .flatMap((entry) => {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : sourceFiles(path);
      return /\.(ts|tsx)$/.test(entry.name) && !/(\.generated\.tsx?|\.test\.tsx?|\.d\.ts)$/.test(entry.name) ? [path] : [];
    })
    .sort();
}

/** Every extension whose page sources declare messages, by directory name. */
export function findExtensions(root = FEATURE_PLATFORM) {
  return readdirSync(root, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && existsSync(join(root, entry.name, 'feature-ui', 'src')))
    .map((entry) => entry.name)
    .sort()
    .map((name) => {
      const dir = join(root, name);
      const srcDir = join(dir, 'feature-ui', 'src');
      const files = sourceFiles(srcDir).filter((file) => /\bdefineMessages\b/.test(readFileSync(file, 'utf8')));
      if (!files.length) return null;
      const featureId = readFeatureId(join(dir, 'feature.yaml'));
      return {
        name,
        featureId,
        prefix: `extensions.${camelCase(featureId)}.`,
        files,
        modulePath: join(srcDir, MODULE_NAME),
      };
    })
    .filter(Boolean);
}

const propertyName = (name, file) => {
  if (ts.isIdentifier(name) || ts.isStringLiteral(name)) return name.text;
  throw new Error(`${rel(file)}: a message key must be a plain name`);
};

/** A string literal, a template with no substitution, or a `+` chain of them. */
function stringValue(node, file) {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  if (ts.isParenthesizedExpression(node)) return stringValue(node.expression, file);
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
    return stringValue(node.left, file) + stringValue(node.right, file);
  }
  const { line } = ts.getLineAndCharacterOfPosition(node.getSourceFile(), node.getStart());
  throw new Error(`${rel(file)}:${line + 1}: a message's id, defaultMessage and description must be string literals`);
}

const isDefineMessages = (callee) =>
  (ts.isIdentifier(callee) && callee.text === 'defineMessages') ||
  (ts.isPropertyAccessExpression(callee) && callee.name.text === 'defineMessages');

/**
 * The messages one source file declares, in its order: every `defineMessages({ ... })` call (with
 * or without its type argument), each value `{ id, defaultMessage, description }`. A call this
 * cannot read is refused, never skipped.
 */
export function readMessages(file) {
  const text = readFileSync(file, 'utf8');
  const source = ts.createSourceFile(
    file,
    text,
    ts.ScriptTarget.Latest,
    true,
    file.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  const out = [];
  const visit = (node) => {
    if (ts.isCallExpression(node) && isDefineMessages(node.expression)) {
      const [argument] = node.arguments;
      const { line } = ts.getLineAndCharacterOfPosition(source, node.getStart(source));
      if (!argument || !ts.isObjectLiteralExpression(argument)) {
        throw new Error(`${rel(file)}:${line + 1}: defineMessages takes an object literal of messages`);
      }
      for (const property of argument.properties) {
        if (!ts.isPropertyAssignment(property) || !ts.isObjectLiteralExpression(property.initializer)) {
          throw new Error(`${rel(file)}:${line + 1}: each message is "key: { id, defaultMessage, description }"`);
        }
        const key = propertyName(property.name, file);
        const fields = {};
        for (const field of property.initializer.properties) {
          if (!ts.isPropertyAssignment(field))
            throw new Error(`${rel(file)}: message "${key}" holds something other than its three fields`);
          fields[propertyName(field.name, file)] = stringValue(field.initializer, file);
        }
        const extra = Object.keys(fields).filter((name) => !['id', 'defaultMessage', 'description'].includes(name));
        if (extra.length) throw new Error(`${rel(file)}: message "${key}" has unknown fields: ${extra.join(', ')}`);
        out.push({ key, id: fields.id, defaultMessage: fields.defaultMessage, description: fields.description, file });
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return out;
}

/** The element types of a parsed message that the formatter does not handle, by name. */
function unsupported(elements, found = new Set()) {
  for (const element of elements) {
    if (!SUPPORTED.has(element.type)) found.add(TYPE[element.type] ?? String(element.type));
    if (element.type === TYPE.number && element.style) found.add(`a number with a style (${String(element.style)})`);
    if (element.type === TYPE.select || element.type === TYPE.plural) {
      for (const option of Object.values(element.options)) unsupported(option.value, found);
    }
    if (element.type === TYPE.tag) unsupported(element.children, found);
  }
  return found;
}

/** Every extension and its checked messages; throws naming the first problem. */
export function collect(root = FEATURE_PLATFORM) {
  const seen = new Map();
  return findExtensions(root).map((extension) => {
    const messages = extension.files.flatMap((file) => readMessages(file));
    for (const message of messages) {
      const where = `${rel(message.file)}: "${message.key}"`;
      if (!message.id?.startsWith(extension.prefix)) throw new Error(`${where}: its id must start with ${extension.prefix}`);
      if (seen.has(message.id)) throw new Error(`${where}: id ${message.id} is also declared in ${seen.get(message.id)}`);
      seen.set(message.id, rel(message.file));
      if (!message.defaultMessage) throw new Error(`${where}: no defaultMessage`);
      if (!message.description?.trim()) throw new Error(`${where}: no description for the translators`);
      let parsed;
      try {
        parsed = parseMessage(message.defaultMessage);
      } catch (error) {
        throw new Error(`${where}: the English is not valid ICU: ${error instanceof Error ? error.message : String(error)}`);
      }
      const kinds = unsupported(parsed);
      if (kinds.size) {
        throw new Error(`${where}: the formatter does not handle ${[...kinds].join(', ')}; format the value in the code and pass the text`);
      }
    }
    return { ...extension, messages };
  });
}

/** The translation catalogs next to `en.json`, by locale: every `<locale>.json` except `en.json`. */
export function readTranslations(catalogDir = CATALOG_DIR) {
  return Object.fromEntries(
    readdirSync(catalogDir)
      .filter((name) => /^[a-z]{2,3}(-[A-Za-z0-9]+)*\.json$/.test(name) && name !== 'en.json')
      .sort()
      .map((name) => [name.slice(0, -'.json'.length), readCatalog(join(catalogDir, name))]),
  );
}

/**
 * One extension's catalogs: `en` from its English, and each locale's current, valid entries
 * for its ids. A locale with none is left out. A translation the formatter cannot format is
 * refused, as the English is in `collect`.
 */
export function compileExtension(extension, translations) {
  // The English comes from the sources, not en.json: this runs before the extraction.
  const english = Object.fromEntries(extension.messages.map((m) => [m.id, { defaultMessage: m.defaultMessage }]));
  const catalogs = { en: Object.fromEntries(extension.messages.map((m) => [m.id, parseMessage(m.defaultMessage)])) };
  for (const [locale, catalog] of Object.entries(translations)) {
    // This extension's entries that are current: one whose sourceHash is not the hash of the
    // English in the sources translates older English, and is left out.
    const current = Object.fromEntries(
      extension.messages.filter((m) => catalog[m.id]?.sourceHash === sourceHash(m.defaultMessage)).map((m) => [m.id, catalog[m.id]]),
    );
    // The host build's own per-message check (compileCatalog); an entry it refuses is left out,
    // as make check-ui-i18n-catalog fails on it anyway.
    const { messages } = compileCatalog(english, current, locale);
    for (const [id, elements] of Object.entries(messages)) {
      const kinds = unsupported(elements);
      if (kinds.size) {
        throw new Error(
          `${locale} "${id}": the formatter does not handle ${[...kinds].join(', ')}; format the value in the code and pass the text`,
        );
      }
    }
    if (Object.keys(messages).length) catalogs[locale] = messages;
  }
  return catalogs;
}

const HOST_HEADER = `// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Generated by \`make ui-i18n-extensions\` (scripts/i18n/extension-messages.mjs) from the
 * defineMessages calls of each bundled extension's feature-platform/<extension>/feature-ui/src,
 * one block per file. Do not edit.
 *
 * The extensions' pages are their own bundles and never import this file. It is here so that
 * \`make ui-i18n-extract\` puts their messages in en.json, where they are translated and checked
 * like the UI's own; the same target writes each extension the catalogs its bundle carries.
 */
import { defineMessages } from 'react-intl';
`;

/** The source of `src/i18n/extension-messages.generated.ts`, formatted. */
export async function renderMirror(extensions) {
  const blocks = extensions.flatMap((extension) =>
    extension.files.map((file) => {
      const entries = extension.messages
        .filter((m) => m.file === file)
        .map(
          (m) =>
            `  ${JSON.stringify(m.key)}: { id: ${JSON.stringify(m.id)}, defaultMessage: ${JSON.stringify(m.defaultMessage)}, description: ${JSON.stringify(m.description)} },`,
        );
      const name = basename(file).replace(/\.tsx?$/, '');
      const constant = `${camelCase(extension.featureId)}${name.charAt(0).toUpperCase()}${camelCase(name.slice(1))}Messages`;
      return [`\n/** ${rel(file)} */`, `export const ${constant} = defineMessages({`, ...entries, '});'].join('\n');
    }),
  );
  return format(`${HOST_HEADER}${blocks.join('\n')}\n`, MIRROR);
}

const FORMATTER = `
/** Wraps a tag's text, such as <b>...</b>; give the element the key, as a list of children needs one. */
export type TagFunction = (chunks: ReactNode[], key: string) => ReactNode;
/** A message with no arguments, as react-intl's. */
export type NoMessageValues = Record<never, never>;
/** What a message's arguments take: text and numbers, and a function for each of its tags. */
export type MessageValues = Record<string, string | number | TagFunction>;

/**
 * A message as a file declares it with \`defineMessages\`. \`values\` is never set: its type carries
 * the message's arguments, named by \`defineMessages\`'s type argument, so \`t\` and \`rich\` check
 * each call's values, as react-intl 12 does.
 */
export interface MessageDescriptor<V extends object = MessageValues> {
  id: string;
  defaultMessage: string;
  description: string;
  readonly values?: (values: V) => void;
}

/**
 * Declares the messages a file renders, as the web UI's \`defineMessages\` does
 * (src/ui/src/i18n/README.md): \`defineMessages<{ title: NoMessageValues; count: { readonly count: number } }>({ ... })\`.
 * \`make ui-i18n-extensions\` reads every call.
 */
export function defineMessages<Shape extends Record<string, object>>(messages: {
  [K in keyof Shape]: MessageDescriptor<Shape[K]>;
}): { [K in keyof Shape]: MessageDescriptor<Shape[K]> } {
  return messages;
}

/**
 * A parsed message: the element types of @formatjs/icu-messageformat-parser that this formatter
 * handles (0 text, 1 argument, 2 a plain number argument, 5 select, 6 plural, 7 the # of a plural, 8 a tag).
 */
type Element =
  | { type: 0; value: string }
  | { type: 1; value: string }
  | { type: 2; value: string; style?: null }
  | { type: 5; value: string; options: Record<string, { value: Element[] }> }
  | { type: 6; value: string; options: Record<string, { value: Element[] }>; offset: number; pluralType: 'cardinal' | 'ordinal' }
  | { type: 7 }
  | { type: 8; value: string; children: Element[] };

export interface Text {
  /** The message in the UI's language, or in English when this extension has no translation of it. */
  t(message: MessageDescriptor<NoMessageValues>): string;
  t<V extends Record<string, string | number>>(message: MessageDescriptor<V>, values: V): string;
  /**
   * The same for a message with tags: the text and each tag function's result, in order. Render it
   * through \`React.Children.toArray\`.
   */
  rich<V extends MessageValues>(message: MessageDescriptor<V>, values: V): ReactNode[];
  /** \`value.toLocaleString()\` in the UI's language. */
  number(value: number, options?: Intl.NumberFormatOptions): string;
  /** \`value.toFixed(digits)\` in English; elsewhere the same digits with the language's decimal separator. */
  fixed(value: number, digits: number): string;
  /** \`new Date(value).toLocaleString()\` in the UI's language. */
  date(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string;
}

/**
 * The tag \`Intl\` formats with: none (the browser's default) for English and the pseudo-locale,
 * as the host does, so English text is what \`toLocaleString()\` gives with no tag; the tag otherwise.
 */
const intlLocale = (locale: string): string | undefined => (locale === 'en' || locale === 'en-XA' ? undefined : locale);

const merge = (parts: ReactNode[]): ReactNode[] =>
  parts.reduce<ReactNode[]>((out, part) => {
    const last = out.length - 1;
    if (typeof part === 'string' && typeof out[last] === 'string') out[last] = \`\${out[last] as string}\${part}\`;
    else out.push(part);
    return out;
  }, []);

function formatElements(elements: Element[], values: MessageValues, locale: string, pound: number | null, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  elements.forEach((element, index) => {
    const here = \`\${key}\${index}\`;
    switch (element.type) {
      case 0:
        out.push(element.value);
        break;
      case 1: {
        const value = values[element.value];
        if (typeof value !== 'string' && typeof value !== 'number') throw new Error(\`no value for {\${element.value}}\`);
        out.push(String(value));
        break;
      }
      case 2: {
        const value = values[element.value];
        if (typeof value !== 'number') throw new Error(\`{\${element.value}, number} must be a number\`);
        out.push(new Intl.NumberFormat(locale).format(value));
        break;
      }
      case 7:
        out.push(pound === null ? '#' : new Intl.NumberFormat(locale).format(pound));
        break;
      case 5: {
        const option = element.options[String(values[element.value])] ?? element.options.other;
        out.push(...formatElements(option.value, values, locale, pound, \`\${here}.\`));
        break;
      }
      case 6: {
        const value = values[element.value];
        if (typeof value !== 'number') throw new Error(\`{\${element.value}} must be a number\`);
        const option =
          element.options[\`=\${value}\`] ??
          element.options[new Intl.PluralRules(locale, { type: element.pluralType }).select(value - element.offset)] ??
          element.options.other;
        out.push(...formatElements(option.value, values, locale, value - element.offset, \`\${here}.\`));
        break;
      }
      case 8: {
        const wrap = values[element.value];
        if (typeof wrap !== 'function') throw new Error(\`no function for <\${element.value}>\`);
        out.push(wrap(merge(formatElements(element.children, values, locale, pound, \`\${here}.\`)), \`\${element.value}-\${here}\`));
        break;
      }
    }
  });
  return merge(out);
}

type Message = Pick<MessageDescriptor<never>, 'id' | 'defaultMessage'>;

/**
 * A message's parts in \`language\`'s catalog, else in English, else as written: plural rules and
 * \`#\` in the language of the text shown.
 */
function messageParts(language: string, message: Message, values: MessageValues): ReactNode[] {
  const attempts: Array<[Element[] | undefined, string]> = [
    [CATALOGS[language][message.id], language],
    [CATALOGS.en[message.id], 'en'],
  ];
  for (const [elements, shownIn] of attempts) {
    if (!elements) continue;
    try {
      return formatElements(elements, values, shownIn, null, '');
    } catch {
      // A value the message needs is missing: try the English, then show the English as written.
    }
  }
  return [message.defaultMessage];
}

const plain = (parts: ReactNode[]): string => parts.map((part) => (typeof part === 'string' ? part : '')).join('');

/**
 * The text of this extension's page in \`locale\` (\`FeatureContext.locale\`; absent on older
 * hosts). A language this extension has no catalog for shows the English, and so does a
 * message its catalog lacks. A message's plural rules and \`#\` follow the language it is
 * shown in, as react-intl does; \`number\`, \`fixed\` and \`date\` follow the UI's language.
 */
export function createText(locale: string | undefined): Text {
  const tag = locale ?? 'en';
  const language = CATALOGS[tag] ? tag : 'en';
  const numbers = intlLocale(tag);
  return {
    t: ((message: Message, values: MessageValues = {}) => plain(messageParts(language, message, values))) as Text['t'],
    rich: ((message: Message, values: MessageValues) => messageParts(language, message, values)) as Text['rich'],
    number: (value, options) => value.toLocaleString(numbers, options),
    fixed: (value, digits) =>
      numbers === undefined
        ? value.toFixed(digits)
        : new Intl.NumberFormat(numbers, { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: false }).format(value),
    date: (value, options) => new Date(value).toLocaleString(numbers, options),
  };
}

/**
 * An error this page words itself, thrown where the text is not yet shown (an API helper):
 * \`errorText\` words it in the UI's language where it is shown; its \`message\` is the English,
 * for logs.
 */
export class WordedError extends Error {
  readonly descriptor: MessageDescriptor<never>;
  readonly values: Record<string, string | number>;

  constructor(descriptor: MessageDescriptor<never>, values: Record<string, string | number> = {}) {
    super(plain(messageParts('en', descriptor, values)));
    this.name = 'WordedError';
    this.descriptor = descriptor;
    this.values = values;
  }
}

/** What an error shows: this page's own text in the UI's language, or a server's text as it was sent. */
export function errorText(text: Text, error: unknown): string {
  if (error instanceof WordedError) {
    const word = text.t as unknown as (message: Message, values: Record<string, string | number>) => string;
    return word(error.descriptor, error.values);
  }
  return error instanceof Error ? error.message : String(error);
}
`;

/** The source of one extension's `i18n.generated.ts`, formatted. */
export async function renderModule(extension, translations) {
  const catalogs = compileExtension(extension, translations);
  const source = `// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Generated by \`make ui-i18n-extensions\` (src/ui/scripts/i18n/extension-messages.mjs) from the
 * defineMessages calls of this folder's files and the web UI's catalogs,
 * src/ui/src/i18n/<locale>.json. Do not edit: change the English where the file declares it,
 * translate it in the web UI's catalog (make ui-i18n-revise) and run the target again.
 *
 * The page's text in the UI's language, carried in this bundle (the host's catalogs are not
 * available to extensions). Locales: ${Object.keys(catalogs).join(', ')}.
 */
// Type-only, so nothing is imported at run time: node and the web UI's tests run this file as is.
import type { ReactNode } from 'react';
${FORMATTER}
const CATALOGS: Record<string, Record<string, Element[]>> = ${JSON.stringify(catalogs)};
`;
  return format(source, extension.modulePath);
}

/** Formatted with the web UI's Prettier settings, wherever the file lives. */
async function format(source, filepath) {
  const options = (await prettier.resolveConfig(MIRROR)) ?? {};
  return prettier.format(source, { ...options, filepath });
}

/** Every output path and its rendered text. */
export async function renderAll(root = FEATURE_PLATFORM, catalogDir = CATALOG_DIR) {
  const extensions = collect(root);
  const translations = readTranslations(catalogDir);
  const outputs = [[MIRROR, await renderMirror(extensions)]];
  for (const extension of extensions) outputs.push([extension.modulePath, await renderModule(extension, translations)]);
  return outputs;
}

async function main() {
  const check = process.argv.includes('--check');
  const outputs = await renderAll();
  const stale = outputs.filter(([path, text]) => !existsSync(path) || readFileSync(path, 'utf8') !== text).map(([path]) => rel(path));
  if (check) {
    if (stale.length) {
      console.error(`Out of date (run make ui-i18n-extensions, then commit en.json too):\n  ${stale.join('\n  ')}`);
      process.exit(1);
    }
    console.log(`${outputs.length} files are current.`);
    return;
  }
  for (const [path, text] of outputs) writeFileSync(path, text);
  console.log(`Wrote ${outputs.length} files (${stale.length} changed).`);
}

// Run only when started as a script, not when the UI tests import it; argv[1] is resolved
// through realpath because it is not canonical under a symlinked checkout (as coverage.mjs does).
const startedAsScript = (() => {
  try {
    return Boolean(process.argv[1]) && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url);
  } catch {
    return false;
  }
})();
if (startedAsScript) {
  main().catch((error) => {
    console.error(error instanceof Error ? error.message : String(error));
    process.exit(1);
  });
}
