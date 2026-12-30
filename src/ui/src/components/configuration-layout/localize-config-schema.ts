// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import type { IntlShape, MessageDescriptor } from 'react-intl';

import { configSchemaMessages } from './config-schema-messages.generated';
import { EDITOR_OMITTED_KEYS, humanizeKey, icuEscape, schemaTextId, type SchemaTextKind } from './config-schema-text';

const DESCRIPTORS: ReadonlyMap<string, MessageDescriptor> = new Map(Object.values(configSchemaMessages).map((d) => [String(d.id), d]));

type Node = Record<string, unknown>;
const isNode = (v: unknown): v is Node => typeof v === 'object' && v !== null && !Array.isArray(v);

/**
 * The configuration schema with the text the editor shows in the UI's language (issue #3061).
 *
 * Walks the schema as `collectSchemaTexts` does and replaces each `title`, `description`,
 * `sectionLabel`, `listLabel`, `itemLabel` and `enumLabels` value with its translation, and
 * gives a property with no `title` the translation of the label the editor makes from its key.
 * A text is replaced only when the active catalog translates its message and the message's
 * English is exactly the text this schema holds: a setting this UI build does not know about
 * (a newer stack, an extension) or one whose English changed since keeps its English rather
 * than showing the translation of something else. With no translation in the catalog, as
 * under English, the schema is returned as it is, unchanged and uncopied.
 */
export function localizeConfigSchema<T>(schema: T, intl: Pick<IntlShape, 'formatMessage' | 'messages'>): T {
  if (!isNode(schema)) return schema;
  const catalog = intl.messages ?? {};
  if (Object.keys(catalog).length === 0) return schema;

  const translate = (path: string[], kind: SchemaTextKind, english: unknown, value?: string): string | null => {
    if (typeof english !== 'string' || !english.trim()) return null;
    const id = schemaTextId(path, kind, value);
    const descriptor = DESCRIPTORS.get(id);
    if (!descriptor || !(id in catalog) || descriptor.defaultMessage !== icuEscape(english)) return null;
    return intl.formatMessage(descriptor);
  };

  const visit = (node: Node, path: string[], key: string | null): Node => {
    const out: Node = { ...node };
    if (key !== null) {
      const hasTitle = typeof node.title === 'string' && node.title.trim() !== '';
      if (hasTitle) {
        out.title = translate(path, 'title', node.title) ?? node.title;
      } else if (key !== 'items' && !(typeof node.sectionLabel === 'string' && node.sectionLabel.trim())) {
        const label = translate(path, 'label', humanizeKey(key));
        if (label) out.title = label;
      }
    }
    if (path.length > 0) {
      for (const kind of ['description', 'sectionLabel', 'listLabel', 'itemLabel'] as const) {
        const text = translate(path, kind, node[kind]);
        if (text) out[kind] = text;
      }
      if (isNode(node.enumLabels)) {
        out.enumLabels = Object.fromEntries(
          Object.entries(node.enumLabels).map(([value, label]) => [value, translate(path, 'enum', label, value) ?? label]),
        );
      }
    }
    if (isNode(node.properties)) {
      out.properties = Object.fromEntries(
        Object.entries(node.properties).map(([childKey, child]) =>
          isNode(child) && !(path.length === 0 && EDITOR_OMITTED_KEYS.includes(childKey))
            ? [childKey, visit(child, [...path, childKey], childKey)]
            : [childKey, child],
        ),
      );
    }
    if (isNode(node.items)) out.items = visit(node.items, [...path, 'items'], 'items');
    return out;
  };

  return visit(schema, [], null) as T;
}
