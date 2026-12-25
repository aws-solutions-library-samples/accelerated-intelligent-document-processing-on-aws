// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The text of the configuration schema that the configuration editor shows, and the
 * message id each piece of it is catalogued under (issue #3061).
 *
 * The editor's labels, section headings, help text and option names are not in the
 * UI's source: they come from the configuration schema in
 * `patterns/unified/template.yaml` (`UpdateSchemaConfigG2.Properties.Schema`), which the
 * stack stores and the UI fetches. To translate them, `make ui-i18n-config-schema`
 * walks that schema with `collectSchemaTexts` below and writes every text it finds into
 * `config-schema-messages.generated.ts` as an ordinary message, so it is extracted into
 * `en.json` and translated like any other. At render time `localizeConfigSchema`
 * (`localize-config-schema.ts`) walks the fetched schema the same way and replaces a text
 * with its translation only when the catalogued English is exactly the text the schema
 * holds, so a setting the UI build does not know about, or whose English changed, shows
 * its English rather than a translation of something else.
 *
 * This module has no imports, so the generator (`scripts/i18n/config-schema-messages.mjs`,
 * run by Node with its type stripping) and the UI share it as it is.
 */

/** A schema node, as far as this module reads it. */
export interface SchemaTextNode {
  title?: unknown;
  description?: unknown;
  sectionLabel?: unknown;
  listLabel?: unknown;
  itemLabel?: unknown;
  enumLabels?: unknown;
  properties?: unknown;
  items?: unknown;
  [key: string]: unknown;
}

/**
 * Where a text sits on its node. `label` is not a schema attribute: it is the text the
 * editor makes from a property's key when the property has no `title` (`humanizeKey`).
 */
export type SchemaTextKind = 'title' | 'label' | 'description' | 'sectionLabel' | 'listLabel' | 'itemLabel' | 'enum';

export interface SchemaText {
  /** The message id, `configSchema.<path>.<kind>`, or `...enum.<value>` for an option. */
  id: string;
  kind: SchemaTextKind;
  /** The property keys from the schema root to the node; `items` marks a list's item schema. */
  path: string[];
  /** For `enum`, the stored value the text names. */
  value?: string;
  /** The text as the schema holds it. */
  english: string;
}

// Small acronyms are upper-cased: "model_lambda_hook_arn" -> "Model Lambda Hook ARN".
const ACRONYMS = new Set(['ocr', 'llm', 'hitl', 'arn', 'bda', 'id', 'url', 'api', 'ui', 's3']);

/**
 * A concise, human-readable label for a schema key with no `title`.
 * e.g. "assessment_integration" -> "Assessment Integration", "top_p" -> "Top P".
 */
export function humanizeKey(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2') // camelCase -> spaced
    .split(/[_\s]+/)
    .filter(Boolean)
    .map((w) => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w.charAt(0).toUpperCase() + w.slice(1)))
    .join(' ');
}

/** One id segment from a key or an enum value: its alphanumeric runs, lower camel case after the first. */
export function idSegment(raw: string): string {
  const words = raw.split(/[^A-Za-z0-9]+/).filter(Boolean);
  if (words.length === 0) return 'empty';
  return words.map((w, i) => (i === 0 ? w : w.charAt(0).toUpperCase() + w.slice(1))).join('');
}

export function schemaTextId(path: string[], kind: SchemaTextKind, value?: string): string {
  const segments = ['configSchema', ...path.map(idSegment), kind];
  if (kind === 'enum') segments.push(idSegment(value ?? ''));
  return segments.join('.');
}

const ICU_SYNTAX = new Set(['{', '}', '<', '>']);

/**
 * The ICU message whose formatted text is `text` exactly: braces and angle brackets are
 * quoted, so a schema text that shows `{field}` or `<value>` is not read as an argument or a
 * tag, and every apostrophe is doubled. A quoted run takes in the apostrophes next to it.
 */
export function icuEscape(text: string): string {
  let out = '';
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ICU_SYNTAX.has(ch)) {
      let run = '';
      while (i < text.length && (ICU_SYNTAX.has(text[i]) || text[i] === "'")) {
        run += text[i] === "'" ? "''" : text[i];
        i += 1;
      }
      out += `'${run}'`;
    } else {
      out += ch === "'" ? "''" : ch;
      i += 1;
    }
  }
  return out;
}

/**
 * Top-level schema keys the configuration editor does not render as settings: the
 * document classes have their own editor (the Document Schema tab), so
 * `ConfigurationLayout` leaves them out of the form and their text is not collected.
 */
export const EDITOR_OMITTED_KEYS: readonly string[] = ['classes'];

const asText = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);
const isNode = (v: unknown): v is SchemaTextNode => typeof v === 'object' && v !== null && !Array.isArray(v);

/**
 * Every text of the schema the editor can show, in schema order: a property's `title`
 * (or, with none, the `label` made from its key), `description`, `sectionLabel`,
 * `listLabel`, `itemLabel` and each `enumLabels` value, walking `properties` and `items`.
 * The root itself has no key and is not shown, so only its properties are read.
 */
export function collectSchemaTexts(schema: unknown): SchemaText[] {
  const found: SchemaText[] = [];
  const add = (path: string[], kind: SchemaTextKind, english: string, value?: string): void => {
    found.push({ id: schemaTextId(path, kind, value), kind, path, english, ...(value !== undefined ? { value } : {}) });
  };
  const visit = (node: SchemaTextNode, path: string[], key: string | null): void => {
    if (key !== null) {
      const title = asText(node.title);
      if (title) add(path, 'title', title);
      else if (key !== 'items' && !asText(node.sectionLabel)) add(path, 'label', humanizeKey(key));
    }
    if (path.length > 0) {
      for (const kind of ['description', 'sectionLabel', 'listLabel', 'itemLabel'] as const) {
        const text = asText(node[kind]);
        if (text) add(path, kind, text);
      }
      if (isNode(node.enumLabels)) {
        for (const [value, label] of Object.entries(node.enumLabels)) {
          const text = asText(label);
          if (text) add(path, 'enum', text, value);
        }
      }
    }
    if (isNode(node.properties)) {
      for (const [childKey, child] of Object.entries(node.properties)) {
        if (path.length === 0 && EDITOR_OMITTED_KEYS.includes(childKey)) continue;
        if (isNode(child)) visit(child, [...path, childKey], childKey);
      }
    }
    if (isNode(node.items)) visit(node.items, [...path, 'items'], 'items');
  };
  if (isNode(schema)) visit(schema, [], null);
  return found;
}
