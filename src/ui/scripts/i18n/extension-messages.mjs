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
 * English is declared beside its code, in `feature-ui/src/messages.ts`, as
 * `export const messages = { key: { id, defaultMessage, description }, ... }`, with ids
 * under `extensions.<featureId in camelCase>.`. This writes:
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
import { dirname, join, relative } from 'node:path';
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

/** Every extension with a `feature-ui/src/messages.ts`, by directory name. */
export function findExtensions(root = FEATURE_PLATFORM) {
  return readdirSync(root, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && existsSync(join(root, entry.name, 'feature-ui', 'src', 'messages.ts')))
    .map((entry) => entry.name)
    .sort()
    .map((name) => {
      const dir = join(root, name);
      const featureId = readFeatureId(join(dir, 'feature.yaml'));
      return {
        name,
        featureId,
        prefix: `extensions.${camelCase(featureId)}.`,
        messagesPath: join(dir, 'feature-ui', 'src', 'messages.ts'),
        modulePath: join(dir, 'feature-ui', 'src', MODULE_NAME),
      };
    });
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

/**
 * The messages one `messages.ts` declares, in its order: `export const messages = { ... }`
 * (optionally `satisfies` a type), each value `{ id, defaultMessage, description }`.
 */
export function readMessages(file) {
  const source = ts.createSourceFile(file, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TS);
  let initializer;
  for (const statement of source.statements) {
    if (!ts.isVariableStatement(statement)) continue;
    if (!statement.modifiers?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword)) continue;
    for (const declaration of statement.declarationList.declarations) {
      if (ts.isIdentifier(declaration.name) && declaration.name.text === 'messages') initializer = declaration.initializer;
    }
  }
  while (
    initializer &&
    (ts.isSatisfiesExpression(initializer) || ts.isAsExpression(initializer) || ts.isParenthesizedExpression(initializer))
  ) {
    initializer = initializer.expression;
  }
  if (!initializer || !ts.isObjectLiteralExpression(initializer)) {
    throw new Error(`${rel(file)}: expected "export const messages = { ... }"`);
  }
  return initializer.properties.map((property) => {
    if (!ts.isPropertyAssignment(property) || !ts.isObjectLiteralExpression(property.initializer)) {
      throw new Error(`${rel(file)}: each message is "key: { id, defaultMessage, description }"`);
    }
    const key = propertyName(property.name, file);
    const fields = {};
    for (const field of property.initializer.properties) {
      if (!ts.isPropertyAssignment(field)) throw new Error(`${rel(file)}: message "${key}" holds something other than its three fields`);
      fields[propertyName(field.name, file)] = stringValue(field.initializer, file);
    }
    const extra = Object.keys(fields).filter((name) => !['id', 'defaultMessage', 'description'].includes(name));
    if (extra.length) throw new Error(`${rel(file)}: message "${key}" has unknown fields: ${extra.join(', ')}`);
    return { key, id: fields.id, defaultMessage: fields.defaultMessage, description: fields.description };
  });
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
    const messages = readMessages(extension.messagesPath);
    for (const message of messages) {
      const where = `${rel(extension.messagesPath)}: "${message.key}"`;
      if (!message.id?.startsWith(extension.prefix)) throw new Error(`${where}: its id must start with ${extension.prefix}`);
      if (seen.has(message.id)) throw new Error(`${where}: id ${message.id} is also declared in ${seen.get(message.id)}`);
      seen.set(message.id, rel(extension.messagesPath));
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
 * for its ids. A locale with none is left out.
 */
export function compileExtension(extension, translations) {
  // The English comes from messages.ts, not en.json: this runs before the extraction.
  const english = Object.fromEntries(extension.messages.map((m) => [m.id, { defaultMessage: m.defaultMessage }]));
  const catalogs = { en: Object.fromEntries(extension.messages.map((m) => [m.id, parseMessage(m.defaultMessage)])) };
  for (const [locale, catalog] of Object.entries(translations)) {
    // This extension's entries that are current: one whose sourceHash is not the hash of the
    // English in messages.ts translates older English, and is left out.
    const current = Object.fromEntries(
      extension.messages.filter((m) => catalog[m.id]?.sourceHash === sourceHash(m.defaultMessage)).map((m) => [m.id, catalog[m.id]]),
    );
    // The host build's own per-message check (compileCatalog); an entry it refuses is left out,
    // as make check-ui-i18n-catalog fails on it anyway.
    const { messages } = compileCatalog(english, current, locale);
    if (Object.keys(messages).length) catalogs[locale] = messages;
  }
  return catalogs;
}

const HOST_HEADER = `// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Generated by \`make ui-i18n-extensions\` (scripts/i18n/extension-messages.mjs) from each bundled
 * extension's feature-platform/<extension>/feature-ui/src/messages.ts. Do not edit.
 *
 * The extensions' pages are their own bundles and never import this file. It is here so that
 * \`make ui-i18n-extract\` puts their messages in en.json, where they are translated and checked
 * like the UI's own; the same target writes each extension the catalogs its bundle carries.
 */
import { defineMessages } from 'react-intl';
`;

/** The source of `src/i18n/extension-messages.generated.ts`, formatted. */
export async function renderMirror(extensions) {
  const blocks = extensions.map((extension) => {
    const entries = extension.messages.map(
      (m) =>
        `  ${JSON.stringify(m.key)}: { id: ${JSON.stringify(m.id)}, defaultMessage: ${JSON.stringify(m.defaultMessage)}, description: ${JSON.stringify(m.description)} },`,
    );
    return [
      `\n/** ${rel(extension.messagesPath)} */`,
      `export const ${camelCase(extension.featureId)}Messages = defineMessages({`,
      ...entries,
      '});',
    ].join('\n');
  });
  return format(`${HOST_HEADER}${blocks.join('\n')}\n`, MIRROR);
}

const FORMATTER = `
/** A message as messages.ts declares it. */
export interface MessageDescriptor {
  id: string;
  defaultMessage: string;
  description: string;
}

/**
 * A parsed message: the element types of @formatjs/icu-messageformat-parser that this formatter
 * handles (0 text, 1 argument, 2 a plain number argument, 5 select, 6 plural, 7 the # of a plural, 8 a tag).
 */
type Element =
  | { type: 0; value: string }
  | { type: 1; value: string }
  | { type: 2; value: string }
  | { type: 5; value: string; options: Record<string, { value: Element[] }> }
  | { type: 6; value: string; options: Record<string, { value: Element[] }>; offset: number; pluralType: 'cardinal' | 'ordinal' }
  | { type: 7 }
  | { type: 8; value: string; children: Element[] };

/** Wraps a tag's text, such as <b>...</b>; give the element the key, as a list of children needs one. */
export type TagFunction = (chunks: ReactNode[], key: string) => ReactNode;
export type Values = Record<string, string | number>;
export type RichValues = Record<string, string | number | TagFunction>;

export interface Text {
  /** The message in the UI's language, or in English when this extension has no translation of it. */
  t(message: MessageDescriptor, values?: Values): string;
  /** The same for a message with tags: the text and each tag function's result, in order. */
  rich(message: MessageDescriptor, values: RichValues): ReactNode[];
  /** \`value.toLocaleString()\` in the UI's language. */
  number(value: number, options?: Intl.NumberFormatOptions): string;
  /** \`value.toFixed(digits)\` in English; elsewhere the same digits with the language's decimal separator. */
  fixed(value: number, digits: number): string;
  /** \`new Date(value).toLocaleString()\` in the UI's language. */
  date(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string;
}

/**
 * The tag \`Intl\` formats with: none (the browser's default) for English and the pseudo-locale,
 * as the host does, so English text is what \`toLocaleString()\` gave before; the tag otherwise.
 */
const intlLocale = (locale: string): string | undefined => (locale === 'en' || locale === 'en-XA' ? undefined : locale);

const merge = (parts: ReactNode[]): ReactNode[] =>
  parts.reduce<ReactNode[]>((out, part) => {
    const last = out.length - 1;
    if (typeof part === 'string' && typeof out[last] === 'string') out[last] = \`\${out[last] as string}\${part}\`;
    else out.push(part);
    return out;
  }, []);

function formatElements(elements: Element[], values: RichValues, locale: string | undefined, pound: number | null, key: string): ReactNode[] {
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
  const format = (message: MessageDescriptor, values: RichValues): ReactNode[] => {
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
  };
  return {
    t: (message, values = {}) => format(message, values).map((part) => (typeof part === 'string' ? part : '')).join(''),
    rich: (message, values) => format(message, values),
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
  readonly descriptor: MessageDescriptor;
  readonly values?: Values;

  constructor(descriptor: MessageDescriptor, values?: Values) {
    super(createText('en').t(descriptor, values));
    this.name = 'WordedError';
    this.descriptor = descriptor;
    this.values = values;
  }
}

/** What an error shows: this page's own text in the UI's language, or a server's text as it was sent. */
export function errorText(text: Text, error: unknown): string {
  if (error instanceof WordedError) return text.t(error.descriptor, error.values);
  return error instanceof Error ? error.message : String(error);
}
`;

/** The source of one extension's `i18n.generated.ts`, formatted. */
export async function renderModule(extension, translations) {
  const catalogs = compileExtension(extension, translations);
  const source = `// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Generated by \`make ui-i18n-extensions\` (src/ui/scripts/i18n/extension-messages.mjs) from
 * ./messages.ts and the web UI's catalogs, src/ui/src/i18n/<locale>.json. Do not edit: change the
 * English in messages.ts, translate it in the web UI's catalog (make ui-i18n-revise) and run the
 * target again.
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
