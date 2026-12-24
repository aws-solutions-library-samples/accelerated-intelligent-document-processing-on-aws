// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Adding and removing list items, and adding fields the extraction left out, in the
 * ground-truth editor (Test Studio annotation), driven by the section's class schema.
 *
 * Pure functions over the section result and the class schema; the editor
 * (`SectionEditor`) applies them and the field renderer only asks what to offer.
 *
 * - **What a new item or field is.** Its shape comes from the schema: an object gets
 *   every property it declares (and `null` for a required name it gives no shape), a
 *   list starts with as many empty items as its `minItems` asks for (none without
 *   one), and every other value is `null`, which is what extraction writes for a value
 *   it did not find, so a row added and left blank evaluates as a row with nothing in
 *   it rather than as invented values.
 * - **What may be added or removed.** Only where the schema describes the list or the
 *   object: an item is added while the list is under its `maxItems` and removed while
 *   it is over its `minItems`, and a field is offered only if the object's schema
 *   declares it.
 * - **What a save must not introduce.** `introducedViolations` compares the working
 *   copy with the section as loaded and returns the `minItems`, `maxItems` and
 *   `required` violations the edits added. Violations the loaded labels already had
 *   are not counted, so a label that never conformed can still be corrected.
 * - **Confidence and boxes follow their row.** `explainability_info` is positional,
 *   so removing an item removes the same item there too; otherwise every row after
 *   it would show the confidence and bounding box of the row before it. An added
 *   item has no entry (one a removed row left past the end of the list is dropped), so
 *   it shows neither.
 */

import { derefLocal } from '../../utils/idpSchemaExtensions';
import { configClassName } from './config-class-options';

type Json = Record<string, unknown>;
export type ValuePath = (string | number)[];

/** The class schema of `documentClass` in the configuration, or null where there is none whose fields can be read. */
export const findClassSchema = (mergedConfig: Json | null | undefined, documentClass: string | null | undefined): Json | null => {
  if (!mergedConfig || !documentClass) return null;
  const classes = mergedConfig.classes;
  if (!Array.isArray(classes)) return null;
  const nameOf = configClassName;
  const objects = classes.filter((c): c is Json => !!c && typeof c === 'object');
  const lower = documentClass.toLowerCase();
  const found = objects.find((c) => nameOf(c) === documentClass) ?? objects.find((c) => nameOf(c).toLowerCase() === lower) ?? null;
  // Only a class whose fields these helpers can read: a pre-migration class (fields
  // under `attributes`) or one built with `allOf` would offer no control anywhere, so
  // it is reported as unavailable instead, which the editor explains.
  if (!found) return null;
  const props = resolve(found, found).properties;
  return props && typeof props === 'object' && !Array.isArray(props) && Object.keys(props).length > 0 ? found : null;
};

const typesOf = (node: Json): string[] => {
  const t = node.type;
  if (typeof t === 'string') return [t];
  if (Array.isArray(t)) return t.filter((x): x is string => typeof x === 'string');
  return [];
};

/**
 * The node with its local `$ref` resolved, and, for an `anyOf`/`oneOf` with no shape of
 * its own (the usual nullable spelling), its first branch that has one.
 */
const resolve = (node: unknown, root: Json): Json => {
  const resolved = derefLocal(node, root);
  if (resolved.properties || resolved.items || typesOf(resolved).length > 0) return resolved;
  for (const key of ['anyOf', 'oneOf'] as const) {
    const branches = resolved[key];
    if (Array.isArray(branches)) {
      for (const branch of branches) {
        const b = derefLocal(branch, root);
        if (b.properties || b.items || typesOf(b).some((t) => t !== 'null')) return { ...b, ...stripComposition(resolved, key) };
      }
    }
  }
  return resolved;
};

const stripComposition = (node: Json, key: string): Json => {
  const { [key]: _drop, ...rest } = node;
  return rest;
};

const isObjectSchema = (node: Json): boolean => !!node.properties || typesOf(node).includes('object');
const isArraySchema = (node: Json): boolean => !!node.items || typesOf(node).includes('array');
const isPlainObject = (v: unknown): v is Json => !!v && typeof v === 'object' && !Array.isArray(v);

/** The schema of the value at `path` (relative to `inference_result`), or null where the schema does not say. */
export const schemaAt = (root: Json | null, path: ValuePath): Json | null => {
  if (!root) return null;
  let node: Json = resolve(root, root);
  for (const seg of path) {
    if (typeof seg === 'number') {
      if (!isArraySchema(node) || !node.items || typeof node.items !== 'object' || Array.isArray(node.items)) return null;
      node = resolve(node.items, root);
    } else {
      const props = node.properties as Json | undefined;
      if (!props || !Object.prototype.hasOwnProperty.call(props, seg)) return null;
      node = resolve(props[seg], root);
    }
  }
  return node;
};

/** The value a new item or field of this schema starts with. */
export const emptyValueFor = (node: Json | null, root: Json, depth = 0): unknown => {
  if (!node || depth > 8) return null;
  const n = resolve(node, root);
  if (isArraySchema(n) && !isObjectSchema(n)) {
    // As many empty items as the list's minItems asks for, so a new value passes the save check.
    const { min, max } = listLimits(n);
    const count = Math.min(min, max);
    const items = n.items && typeof n.items === 'object' && !Array.isArray(n.items) ? (n.items as Json) : null;
    return Array.from({ length: count }, () => emptyValueFor(items, root, depth + 1));
  }
  if (isObjectSchema(n) && n.properties && typeof n.properties === 'object') {
    const out: Json = {};
    Object.entries(n.properties as Json).forEach(([key, child]) => {
      out[key] = emptyValueFor(resolve(child, root), root, depth + 1);
    });
    // A required field the schema declares no shape for starts null, so a new value
    // never fails the save check's required rule.
    if (Array.isArray(n.required)) {
      n.required.forEach((name) => {
        if (typeof name === 'string' && !Object.prototype.hasOwnProperty.call(out, name)) out[name] = null;
      });
    }
    return out;
  }
  return null;
};

/** A list's `minItems` and `maxItems`; a missing or malformed bound is no bound. */
export const listLimits = (node: Json | null): { min: number; max: number } => {
  const num = (v: unknown, fallback: number): number => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : fallback);
  return { min: num(node?.minItems, 0), max: num(node?.maxItems, Number.POSITIVE_INFINITY) };
};

/**
 * Whether an item schema says what an item is: fields, items or a scalar type. An
 * unresolved `$ref`, or an object with no fields, does not.
 */
const describesValue = (node: Json): boolean =>
  !!node.properties || !!node.items || typesOf(node).some((t) => t !== 'object' && t !== 'null');

/** The resolved item schema of the list schema `node`, or null where it does not describe its items. */
const itemSchemaOf = (node: Json | null, root: Json): Json | null => {
  if (!node || !isArraySchema(node) || !node.items || typeof node.items !== 'object' || Array.isArray(node.items)) return null;
  const items = resolve(node.items, root);
  return describesValue(items) ? items : null;
};

/** What the editor may offer on the list at `path`, or null where the schema does not describe its items. */
export const listEditing = (
  root: Json | null,
  path: ValuePath,
  length: number,
): { canAdd: boolean; canRemove: boolean; min: number; max: number } | null => {
  if (!root) return null;
  const node = schemaAt(root, path);
  if (!node || !itemSchemaOf(node, root)) return null;
  const { min, max } = listLimits(node);
  return { canAdd: length < max, canRemove: length > min, min, max };
};

/** The schema's properties the object at `path` does not hold, in schema order. */
export const missingFields = (root: Json | null, path: ValuePath, value: unknown): string[] => {
  if (!isPlainObject(value)) return [];
  const node = schemaAt(root, path);
  if (!node || !node.properties || typeof node.properties !== 'object') return [];
  return Object.keys(node.properties as Json).filter((key) => !Object.prototype.hasOwnProperty.call(value, key));
};

/** `value` with the node at `path` replaced by `update(node)`; containers on the way are copied. */
const updateAt = (value: unknown, path: ValuePath, update: (node: unknown) => unknown): unknown => {
  if (path.length === 0) return update(value);
  const [head, ...rest] = path;
  if (Array.isArray(value) && typeof head === 'number') {
    const copy = [...value];
    copy[head] = updateAt(copy[head], rest, update);
    return copy;
  }
  if (isPlainObject(value) && typeof head === 'string') {
    return { ...value, [head]: updateAt(value[head], rest, update) };
  }
  return value;
};

const inferenceKey = (data: Json): 'inference_result' | 'inferenceResult' =>
  data.inference_result === undefined && data.inferenceResult !== undefined ? 'inferenceResult' : 'inference_result';

/** `explainability_info` with the item at `path[index]` removed, when it holds an entry list there. */
const withoutExplainedItem = (explainability: unknown, path: ValuePath, index: number): unknown => {
  const removeIn = (info: unknown): unknown =>
    updateAt(info, path, (node) => (Array.isArray(node) && index < node.length ? node.filter((_, i) => i !== index) : node));
  if (Array.isArray(explainability)) {
    if (explainability.length === 0) return explainability;
    return [removeIn(explainability[0]), ...explainability.slice(1)];
  }
  if (isPlainObject(explainability)) return removeIn(explainability);
  return explainability;
};

/**
 * `data` with any `explainability_info` entry at `path` removed. A value added here is
 * typed by a person, so a confidence or box recorded for the path (for a value since
 * removed from the labels, or for the `null` it replaces) says nothing about it.
 */
const withoutExplainedPath = (data: Json, path: ValuePath): Json => {
  if (data.explainability_info === undefined || path.length === 0) return data;
  const parent = path.slice(0, -1);
  const last = path[path.length - 1];
  const dropIn = (info: unknown): unknown =>
    updateAt(info, parent, (node) => {
      if (typeof last === 'string' && isPlainObject(node) && Object.prototype.hasOwnProperty.call(node, last)) {
        const { [last]: _drop, ...rest } = node;
        return rest;
      }
      return node;
    });
  const info = data.explainability_info;
  if (Array.isArray(info)) return info.length === 0 ? data : { ...data, explainability_info: [dropIn(info[0]), ...info.slice(1)] };
  return isPlainObject(info) ? { ...data, explainability_info: dropIn(info) } : data;
};

/** The section result with an empty item appended to the list at `path`. */
export const addListItem = (data: Json, root: Json, path: ValuePath): Json => {
  const key = inferenceKey(data);
  const node = schemaAt(root, path);
  const itemSchema = node?.items && typeof node.items === 'object' && !Array.isArray(node.items) ? resolve(node.items, root) : null;
  const item = emptyValueFor(itemSchema, root);
  let length = -1;
  const next: Json = {
    ...data,
    [key]: updateAt(data[key] ?? {}, path, (list) => {
      if (!Array.isArray(list)) return list;
      length = list.length;
      return [...list, item];
    }),
  };
  // Entries past the end of the list (a row removed in the JSON Editor tab leaves its
  // entry behind) would give the new item a confidence and a box it does not have.
  // Nothing was appended (no list at `path`): leave the entries alone.
  if (length < 0 || data.explainability_info === undefined) return next;
  const trim = (info: unknown): unknown =>
    updateAt(info, path, (entries) => (Array.isArray(entries) && entries.length > length ? entries.slice(0, length) : entries));
  const info = data.explainability_info;
  if (Array.isArray(info) && info.length > 0) next.explainability_info = [trim(info[0]), ...info.slice(1)];
  else if (isPlainObject(info)) next.explainability_info = trim(info);
  return next;
};

/** The section result with item `index` of the list at `path` removed, and its explainability entry. */
export const removeListItem = (data: Json, path: ValuePath, index: number): Json => {
  const key = inferenceKey(data);
  const next: Json = {
    ...data,
    [key]: updateAt(data[key] ?? {}, path, (list) => (Array.isArray(list) ? list.filter((_, i) => i !== index) : list)),
  };
  if (data.explainability_info !== undefined) {
    next.explainability_info = withoutExplainedItem(data.explainability_info, path, index);
  }
  return next;
};

/** The section result with the schema field `field` added, empty, to the object at `path`. */
export const addField = (data: Json, root: Json, path: ValuePath, field: string): Json => {
  const key = inferenceKey(data);
  const value = emptyValueFor(schemaAt(root, [...path, field]), root);
  return withoutExplainedPath(
    {
      ...data,
      [key]: updateAt(data[key] ?? {}, path, (obj) =>
        isPlainObject(obj) && !Object.prototype.hasOwnProperty.call(obj, field) ? { ...obj, [field]: value } : obj,
      ),
    },
    [...path, field],
  );
};

/**
 * What an empty (`null`) value at `path` can be filled in as: `object` where its schema
 * is an object with fields, `list` where it is a list the schema describes the items of,
 * and null otherwise (a scalar, typed into as usual).
 */
export const nullFillKind = (root: Json | null, path: ValuePath): 'object' | 'list' | null => {
  if (!root) return null;
  const node = schemaAt(root, path);
  if (!node) return null;
  if (isArraySchema(node) && !isObjectSchema(node)) return itemSchemaOf(node, root) ? 'list' : null;
  return isObjectSchema(node) && node.properties && typeof node.properties === 'object' ? 'object' : null;
};

/**
 * The section result with the `null` at `path` filled in from its schema: an object with
 * every field empty, or a list with one empty item (or as many as its `minItems` asks).
 */
export const fillNull = (data: Json, root: Json, path: ValuePath): Json => {
  const key = inferenceKey(data);
  const kind = nullFillKind(root, path);
  if (!kind) return data;
  const node = schemaAt(root, path);
  let filled: unknown;
  if (kind === 'object') filled = emptyValueFor(node, root);
  else {
    const item = emptyValueFor(resolve(node?.items, root), root);
    const { min, max } = listLimits(node);
    const count = Math.min(Math.max(1, min), max);
    filled = Array.from({ length: count }, () => (item && typeof item === 'object' ? JSON.parse(JSON.stringify(item)) : item));
  }
  return withoutExplainedPath(
    {
      ...data,
      [key]: updateAt(data[key], path, (current) => (current === null || current === undefined ? filled : current)),
    },
    path,
  );
};

/**
 * `after` with each text value the annotator typed into an empty field given its
 * schema's type: a number for a `number` or `integer` field and a boolean for a
 * `boolean` one, where the text reads as one. The editor's input for an empty field
 * stores text, so without this a line item added and filled in would save its amounts
 * as strings. A field counts as empty when it is under a path in `created` (what Add
 * item, Add field and the null fill made, kept up to date by `shiftCreated` as items
 * are removed), or when its loaded value is absent or `null`. The loaded value is read
 * where the item was when the section loaded, undoing `removals` (in order), so a row
 * that moved up after a removal is compared with itself rather than with the row it
 * replaced. Other values are left as they are.
 */
export const coerceFilledValues = (
  root: Json | null,
  before: unknown,
  after: unknown,
  created: ValuePath[] = [],
  removals: ListRemoval[] = [],
): unknown => {
  if (!root) return after;
  const isCreated = (path: ValuePath): boolean =>
    created.some((prefix) => prefix.length <= path.length && prefix.every((seg, i) => seg === path[i]));
  const loadedIndex = (path: ValuePath, i: number): number => loadedIndexOf(removals, path, i);
  const walk = (val: unknown, prev: unknown, node: Json | null, path: ValuePath, depth: number): unknown => {
    if (!node || depth > 12) return val;
    const n = resolve(node, root);
    if (Array.isArray(val)) {
      const items = n.items && typeof n.items === 'object' && !Array.isArray(n.items) ? (n.items as Json) : null;
      return val.map((item, i) => walk(item, Array.isArray(prev) ? prev[loadedIndex(path, i)] : undefined, items, [...path, i], depth + 1));
    }
    if (isPlainObject(val)) {
      const props = (n.properties as Json | undefined) ?? {};
      const out: Json = {};
      Object.entries(val).forEach(([k, child]) => {
        out[k] = Object.prototype.hasOwnProperty.call(props, k)
          ? walk(child, isPlainObject(prev) ? prev[k] : undefined, props[k] as Json, [...path, k], depth + 1)
          : child;
      });
      return out;
    }
    if (typeof val !== 'string') return val;
    // A value the controls created, or one typed into a field that was empty.
    if (!isCreated(path) && prev !== null && prev !== undefined) return val;
    const types = typesOf(n);
    if (types.includes('string')) return val;
    const text = val.trim();
    if ((types.includes('number') || types.includes('integer')) && text !== '' && Number.isFinite(Number(text))) {
      return Number(text);
    }
    if (types.includes('boolean') && (text === 'true' || text === 'false')) return text === 'true';
    return val;
  };
  return walk(after, before, root, [], 0);
};

export interface StructureViolation {
  kind: 'minItems' | 'maxItems' | 'required';
  /** The list's or object's path, as `LineItems[0].Rate` reads. */
  path: string;
  /** `minItems`/`maxItems`: the bound. */
  limit?: number;
  /** `required`: the missing field. */
  field?: string;
}

const pathText = (path: ValuePath): string => {
  let out = '';
  for (const seg of path) {
    if (typeof seg === 'number') out += `[${seg}]`;
    else out += out ? `.${seg}` : seg;
  }
  return out;
};

/** The `minItems`, `maxItems` and `required` violations of `value` against the class schema. */
export const structureViolations = (root: Json | null, value: unknown): StructureViolation[] => {
  if (!root) return [];
  const found: StructureViolation[] = [];
  const walk = (val: unknown, node: Json | null, path: ValuePath, depth: number) => {
    if (!node || depth > 12) return;
    const n = resolve(node, root);
    if (Array.isArray(val)) {
      if (!isArraySchema(n)) return;
      const { min, max } = listLimits(n);
      if (val.length < min) found.push({ kind: 'minItems', path: pathText(path), limit: min });
      if (val.length > max) found.push({ kind: 'maxItems', path: pathText(path), limit: max });
      const items = n.items && typeof n.items === 'object' && !Array.isArray(n.items) ? (n.items as Json) : null;
      val.forEach((item, i) => walk(item, items, [...path, i], depth + 1));
      return;
    }
    if (isPlainObject(val) && isObjectSchema(n)) {
      const required = Array.isArray(n.required) ? n.required.filter((r): r is string => typeof r === 'string') : [];
      required.forEach((field) => {
        if (!Object.prototype.hasOwnProperty.call(val, field)) found.push({ kind: 'required', path: pathText(path), field });
      });
      const props = (n.properties as Json | undefined) ?? {};
      Object.entries(val).forEach(([k, child]) => {
        if (Object.prototype.hasOwnProperty.call(props, k)) walk(child, props[k] as Json, [...path, k], depth + 1);
      });
    }
  };
  walk(value, root, [], 0);
  return found;
};

/**
 * The violations `after` has that `before` did not.
 *
 * Compared per kind, field and path with list indices dropped, counting occurrences, so
 * removing an item does not turn a violation the label already had in a later item into
 * a new one at the index it moved to.
 */
export const introducedViolations = (root: Json | null, before: unknown, after: unknown): StructureViolation[] => {
  if (!root) return [];
  const keyOf = (v: StructureViolation): string => `${v.kind}|${v.path.replace(/\[\d+\]/g, '[]')}|${v.field ?? ''}`;
  const counts = new Map<string, number>();
  structureViolations(root, before).forEach((v) => counts.set(keyOf(v), (counts.get(keyOf(v)) ?? 0) + 1));
  const introduced: StructureViolation[] = [];
  structureViolations(root, after).forEach((v) => {
    const k = keyOf(v);
    const left = counts.get(k) ?? 0;
    if (left > 0) counts.set(k, left - 1);
    else introduced.push(v);
  });
  return introduced;
};

/** What the field renderer needs to offer the controls; built by the editor. */
export interface StructureEditing {
  schema: Json;
  addItem: (path: ValuePath) => void;
  removeItem: (path: ValuePath, index: number) => void;
  addField: (path: ValuePath, field: string) => void;
  fill: (path: ValuePath) => void;
}

/**
 * Where item `i` of the list at `path` was when the section loaded: each removal,
 * undone newest first, moves the items at or after it back down one. The removals'
 * paths are kept in the tree's current coordinates (`shiftRemovals`).
 */
export const loadedIndexOf = (removals: ListRemoval[], path: ValuePath, i: number): number => {
  const samePath = (a: ValuePath, b: ValuePath) => a.length === b.length && a.every((seg, k) => seg === b[k]);
  return removals.reduceRight((j, r) => (samePath(r.path, path) && j >= r.index ? j + 1 : j), i);
};

/** One item removed from a list, in the coordinates of the list at the time. */
export interface ListRemoval {
  path: ValuePath;
  index: number;
}

/** The created paths after item `index` of the list at `listPath` is removed: that item's go, later ones move up. */
export const shiftCreated = (created: ValuePath[], listPath: ValuePath, index: number): ValuePath[] => {
  const under = (p: ValuePath) => p.length > listPath.length && listPath.every((seg, i) => seg === p[i]);
  return created.flatMap((p) => {
    if (!under(p)) return [p];
    const at = p[listPath.length];
    if (typeof at !== 'number' || at < index) return [p];
    if (at === index) return [];
    return [[...listPath, at - 1, ...p.slice(listPath.length + 1)]];
  });
};

/**
 * The recorded removals after item `index` of the list at `listPath` is removed, so
 * each stays in the coordinates the tree has now: a removal inside the removed item
 * goes, and one inside a later item moves up with it.
 */
export const shiftRemovals = (removals: ListRemoval[], listPath: ValuePath, index: number): ListRemoval[] =>
  removals.flatMap((r) => shiftCreated([r.path], listPath, index).map((path) => ({ path, index: r.index })));
