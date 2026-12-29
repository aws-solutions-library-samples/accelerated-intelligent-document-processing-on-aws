import { createIntl, defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';
import { SchemaValidationError } from '../types/common';
import {
  ID_FIELD,
  REF_FIELD,
  X_AWS_IDP_DOCUMENT_TYPE,
  X_AWS_IDP_INSTANCE_ARRAY,
  X_AWS_IDP_MULTI_INSTANCE,
  X_AWS_IDP_ROW_KEY,
} from '../constants/schemaConstants';

/**
 * Client-side PREFLIGHT for the class-level `x-aws-idp-*` rules the BACKEND
 * hard-rejects at config load.
 *
 * Ajv only checks standard JSON-Schema keywords, so before this an invalid
 * `x-aws-idp-instance-array` was displayed with red `errorText` in the inspector
 * and then saved anyway — the message said "will be rejected on save" and Save
 * worked. The rejection arrived later, from the server, on a config the user had
 * been told was a problem.
 *
 * Not a second source of truth: `IDPConfig` stays authoritative, and these mirror
 * `validate_instance_array` and `validate_row_keys` in
 * `idp_common/config/models.py`. Keep them in step — and note the asymmetry: being
 * **stricter** than the backend is the dangerous direction, because this gate
 * blocks Save, so a schema the pipeline would have accepted becomes one the user
 * cannot store at all. The checks below therefore refuse only what the backend
 * refuses, and stay lenient where the backend has more to resolve against (a row
 * class the editor cannot find). The one addition is a local `$ref` that names no
 * definition of the class and no class of the configuration (`unresolvedRefs`): the
 * backend loads it, but passes it through unresolved, so the fields behind it reach
 * extraction with no shape, and the designer exports it as it is.
 *
 * It lives here rather than in `useSchemaValidation` so the inspector's inline
 * warning and the save gate are literally the same predicate. They used to be two
 * hand-kept copies, and the inline one was stricter — it told the user a valid
 * designation "will be rejected on save" while Save succeeded.
 */

/**
 * Resolve a local `#/$defs/<name>` `$ref`, mirroring `deref_schema` in
 * `idp_common/config/schema_utils.py`.
 *
 * Needed for correctness, not tidiness: `{"$ref": "#/$defs/RecordList"}` is the
 * idiom this editor emits for a reusable record type and that several shipped
 * presets use, and the un-dereferenced node has no `type` at all. Type-checking it
 * directly reports 'type "unset" — it must be an array' on a schema the backend
 * dereferences and accepts.
 *
 * An unresolvable ref (remote, dangling, cyclic, or `$defs` simply absent —
 * which is the case in the designer's in-memory shape, where `$defs` is only
 * synthesized at export time) returns the node as-is, so it degrades to the
 * un-dereferenced check exactly as the backend does. `unresolvedRefs` lists the
 * dangling and non-local ones, so the editors can say so instead of degrading
 * silently; a cycle names a definition that exists and is not listed.
 */
export const derefLocal = (node: unknown, root: Record<string, unknown>, seen = new Set<string>()): Record<string, unknown> => {
  if (!node || typeof node !== 'object') return {};
  const asObj = node as Record<string, unknown>;
  const ref = asObj.$ref;
  if (typeof ref !== 'string') return asObj;
  const prefix = '#/$defs/';
  if (!ref.startsWith(prefix) || seen.has(ref)) return asObj;
  const defs = root.$defs;
  if (!defs || typeof defs !== 'object') return asObj;
  const target = (defs as Record<string, unknown>)[ref.slice(prefix.length)];
  if (!target || typeof target !== 'object') return asObj;
  seen.add(ref);
  // Sibling keys on the referencing node layer on top, as the backend does.
  const { $ref: _drop, ...siblings } = asObj;
  return { ...derefLocal(target, root, seen), ...siblings };
};

const isTruthyFlag = (raw: unknown): boolean =>
  raw === true || (typeof raw === 'string' && ['true', 'yes', '1'].includes(raw.trim().toLowerCase()));

/** The designer nests properties under `attributes`; an exported class has them at the top. */
const readShape = (cls: Record<string, unknown>): { properties: Record<string, unknown>; defsRoot: Record<string, unknown> } => {
  const attributes = cls.attributes as { properties?: Record<string, unknown>; $defs?: unknown } | undefined;
  const properties = (attributes?.properties ?? (cls.properties as Record<string, unknown>) ?? {}) as Record<string, unknown>;
  // `$defs` sits beside `properties`, so it is under `attributes` in the designer
  // shape and at the top level in an exported class.
  return { properties, defsRoot: { $defs: attributes?.$defs ?? cls.$defs } };
};

/**
 * The root a class's local `$ref`s resolve against (its `$defs`, in either shape), as
 * the save check reads it. For a caller outside this file that resolves the same refs.
 */
export const classDefsRoot = (cls: unknown): Record<string, unknown> =>
  cls && typeof cls === 'object' ? readShape(cls as Record<string, unknown>).defsRoot : {};

/** A `$ref` in a class schema that nothing here resolves. */
export interface UnresolvedRef {
  /** Where it is, as a JSON pointer into the class (`/attributes/properties/lines/items`). */
  path: string;
  ref: string;
  /**
   * `dangling`: a local `#/$defs/<name>` that names no definition of the class and no
   * class of the configuration. `nonLocal`: any other form, which neither the editor
   * nor the backend (`deref_schema`) follows.
   */
  kind: 'dangling' | 'nonLocal';
}

const LOCAL_REF_PREFIX = '#/$defs/';

/**
 * Every `$ref` in a class schema that `derefLocal` would pass through unresolved,
 * because neither the class's `$defs` nor a class of `classes` (the designer's
 * references to other classes, by name) defines it. `derefLocal` returns such a node
 * as it is, and so does the backend, so a field behind one has no known shape.
 */
export const unresolvedRefs = (cls: unknown, classes: readonly unknown[] = []): UnresolvedRef[] => {
  if (!cls || typeof cls !== 'object') return [];
  const defs = classDefsRoot(cls).$defs;
  const defined = new Set<string>(defs && typeof defs === 'object' ? Object.keys(defs as object) : []);
  for (const c of classes) {
    if (!c || typeof c !== 'object') continue;
    for (const key of ['name', ID_FIELD, X_AWS_IDP_DOCUMENT_TYPE]) {
      const value = (c as Record<string, unknown>)[key];
      if (typeof value === 'string' && value) defined.add(value);
    }
  }
  const found: UnresolvedRef[] = [];
  const walk = (node: unknown, path: string, depth: number) => {
    if (!node || typeof node !== 'object' || depth > 40) return;
    if (Array.isArray(node)) {
      node.forEach((child, i) => walk(child, `${path}/${i}`, depth + 1));
      return;
    }
    const obj = node as Record<string, unknown>;
    const ref = obj.$ref;
    if (typeof ref === 'string') {
      if (!ref.startsWith(LOCAL_REF_PREFIX)) found.push({ path, ref, kind: 'nonLocal' });
      else if (!defined.has(ref.slice(LOCAL_REF_PREFIX.length))) found.push({ path, ref, kind: 'dangling' });
    }
    for (const [key, child] of Object.entries(obj)) {
      if (key !== REF_FIELD) walk(child, `${path}/${key.replace(/~/g, '~0').replace(/\//g, '~1')}`, depth + 1);
    }
  };
  const c = cls as Record<string, unknown>;
  const attributes = c.attributes as Record<string, unknown> | undefined;
  if (attributes && typeof attributes === 'object') walk(attributes, '/attributes', 0);
  if (c.properties) walk(c.properties, '/properties', 0);
  if (c.$defs) walk(c.$defs, '/$defs', 0);
  return found;
};

let englishIntl: IntlShape | null = null;
/** English formatting for callers given no IntlShape, such as useSchemaValidation without an IntlProvider. */
export const english = (): IntlShape => {
  englishIntl ??= createIntl({ locale: 'en', defaultLocale: 'en', messages: {}, onError: () => undefined });
  return englishIntl;
};

const instanceArrayMessages = defineMessages<{
  noneAvailable: NoMessageValues;
  notAProperty: { readonly designated: string; readonly available: string };
  typeUnset: NoMessageValues;
  notAnArray: { readonly designated: string; readonly type: string };
  itemsNotObjects: { readonly designated: string; readonly type: string };
  bothSet: NoMessageValues;
  instancesShadowed: NoMessageValues;
  notAName: NoMessageValues;
}>({
  noneAvailable: {
    id: 'schemaBuilder.instanceArray.validation.noneAvailable',
    defaultMessage: 'none',
    description:
      'Shown in place of the list of available property names, inside the error that says the Instance Array names a property the class does not have, when the class has no property at all.',
  },
  notAProperty: {
    id: 'schemaBuilder.instanceArray.validation.notAProperty',
    defaultMessage: 'Instance Array names "{designated}", which is not a property of this class. Available: {available}.',
    description:
      'Save-blocking validation error in the schema builder (also shown under the Instance Array picker) when the Instance Array setting names a property the class does not have. {designated} is the name entered, shown as stored; {available} is the comma-separated list of the property names of the class, or the word for none.',
  },
  typeUnset: {
    id: 'schemaBuilder.instanceArray.validation.typeUnset',
    defaultMessage: 'unset',
    description:
      'Shown in place of the type, inside the error that says the property named by Instance Array is not an array, when that property declares no type.',
  },
  notAnArray: {
    id: 'schemaBuilder.instanceArray.validation.notAnArray',
    defaultMessage:
      'Instance Array names "{designated}", which is type "{type}" — it must be an array, because each element is one document.',
    description:
      'Save-blocking validation error in the schema builder (also shown under the Instance Array picker) when the property named by Instance Array is not an array. {designated} is the property name, shown as stored; {type} is its JSON Schema type as stored (such as string), or the word for no type.',
  },
  itemsNotObjects: {
    id: 'schemaBuilder.instanceArray.validation.itemsNotObjects',
    defaultMessage:
      'Instance Array names "{designated}", whose items are type "{type}" — each element must be an object representing one document.',
    description:
      'Save-blocking validation error in the schema builder (also shown under the Instance Array picker) when the items of the array named by Instance Array are not objects. {designated} is the property name, shown as stored; {type} is the JSON Schema type of its items as stored (such as string).',
  },
  bothSet: {
    id: 'schemaBuilder.instanceArray.validation.bothSet',
    defaultMessage:
      'A class cannot set both Multi-instance Sections and Instance Array — they are mutually exclusive. Use Multi-instance when the class describes ONE record; use Instance Array when it already lists records.',
    description:
      'Save-blocking validation error in the schema builder when a class sets both Multi-instance Sections and Instance Array. Two sentences of advice follow the first.',
  },
  instancesShadowed: {
    id: 'schemaBuilder.instanceArray.validation.instancesShadowed',
    defaultMessage:
      'Multi-instance Sections wraps this class in a top-level "instances" property, which would shadow the existing property of that name. Rename that property first.',
    description:
      'Save-blocking validation error in the schema builder when Multi-instance Sections is on and the class already has a property named instances.',
  },
  notAName: {
    id: 'schemaBuilder.instanceArray.validation.notAName',
    defaultMessage: 'Instance Array must be the name of a top-level array-of-objects property.',
    description: 'Save-blocking validation error in the schema builder when the stored Instance Array setting is not a property name.',
  },
});

/**
 * Why `x-aws-idp-instance-array: <name>` on this class would be rejected, or
 * `null` if it would be accepted.
 *
 * Returns the reason as prose so the caller can render it either as a save-blocking
 * validation error or as inline `errorText` on the picker — the point being that
 * both come from here.
 */
export const designationProblem = (cls: unknown, designated: string, intl: IntlShape = english()): string | null => {
  if (!cls || typeof cls !== 'object' || !designated) return null;
  const { properties, defsRoot } = readShape(cls as Record<string, unknown>);
  const raw = properties[designated];
  if (!raw || typeof raw !== 'object') {
    const available = Object.keys(properties).sort().join(', ') || intl.formatMessage(instanceArrayMessages.noneAvailable);
    return intl.formatMessage(instanceArrayMessages.notAProperty, { designated, available });
  }
  const spec = derefLocal(raw, defsRoot);
  const specType = spec.type;
  if (specType !== 'array') {
    return intl.formatMessage(instanceArrayMessages.notAnArray, {
      designated,
      type: typeof specType === 'string' ? specType : intl.formatMessage(instanceArrayMessages.typeUnset),
    });
  }
  // Reject ONLY an inline `items` that is explicitly a non-object, exactly as the
  // backend does. `items` absent, `$ref`'d, or typeless (`oneOf`/`allOf`, or just
  // `{properties: …}`) is resolved at runtime and must not be reported as invalid.
  const items = spec.items;
  if (items && typeof items === 'object') {
    const itemsType = derefLocal(items, defsRoot).type;
    if (typeof itemsType === 'string' && itemsType !== 'object') {
      return intl.formatMessage(instanceArrayMessages.itemsNotObjects, { designated, type: itemsType });
    }
  }
  return null;
};

const refMessages = defineMessages<{ dangling: { readonly className: string; readonly ref: string; readonly location: string } }>({
  dangling: {
    id: 'schemaBuilder.ref.validation.dangling',
    defaultMessage:
      'The {className} class refers to {ref} at {location}, but no definition of that class and no class of the configuration has that name, so the configuration cannot be saved. Point it at a class that exists, or remove the reference.',
    description:
      'Save-blocking validation error in the schema builder when a class refers (with a JSON Schema $ref) to a definition or class that does not exist. {className} is the class holding the reference; {ref} is the reference, such as #/$defs/Address; {location} is where it is in the class, such as /attributes/properties/lines/items. The refusal blocks saving the whole configuration, whichever class is being edited.',
  },
});

const rowKeyMessages = defineMessages<{
  notAList: { readonly field: string };
  notFieldNames: { readonly field: string };
  unknownFields: { readonly field: string; readonly fields: string; readonly available: string };
  nested: { readonly field: string };
  notObjects: { readonly field: string };
  multiInstance: NoMessageValues;
}>({
  nested: {
    id: 'schemaBuilder.rowKey.validation.nested',
    defaultMessage:
      'A row key is set inside "{field}". A row key is read only on a top-level list of a document class, so on a nested list it would be ignored. Move it or remove it.',
    description:
      'Save-blocking validation error in the schema builder when a row key is set on a list nested inside a row, or on a class that is not a document class. {field} is the attribute name.',
  },
  notObjects: {
    id: 'schemaBuilder.rowKey.validation.notObjects',
    defaultMessage: 'Row key is set on "{field}", whose rows are not objects with fields. Remove the row key or make each row an object.',
    description:
      'Save-blocking validation error in the schema builder when a row key is set on a list whose items are not objects with fields (for example a list of strings). {field} is the list attribute name.',
  },
  multiInstance: {
    id: 'schemaBuilder.rowKey.validation.multiInstance',
    defaultMessage:
      'A row key cannot be combined with Multi-instance Sections: that wraps the class in a list of instances, so its lists are no longer top-level and the row key would be ignored.',
    description: 'Save-blocking validation error in the schema builder when a class sets both a row key and Multi-instance Sections.',
  },
  notAList: {
    id: 'schemaBuilder.rowKey.validation.notAList',
    defaultMessage: 'Row key is set on "{field}", which is not a list. A row key names the field that identifies a row of a list.',
    description:
      'Save-blocking validation error in the schema builder when the row key extension is set on an attribute that is not a list. {field} is the attribute name.',
  },
  notFieldNames: {
    id: 'schemaBuilder.rowKey.validation.notFieldNames',
    defaultMessage: 'The row key of "{field}" must be a field name or a list of field names.',
    description:
      'Save-blocking validation error in the schema builder when a stored row key is not a field name. {field} is the list attribute name.',
  },
  unknownFields: {
    id: 'schemaBuilder.rowKey.validation.unknownFields',
    defaultMessage: 'The row key of "{field}" names {fields}, which its rows do not have. Available: {available}.',
    description:
      'Save-blocking validation error in the schema builder when the row key of a list names fields its rows do not declare. {field} is the list attribute; {fields} and {available} are comma-separated field names.',
  },
});

/**
 * Item field names of a list, through a local `$ref` or a designer class reference.
 * `'not-objects'` when the rows are resolved and are not objects with fields, which
 * the backend refuses; `null` only for a `$ref` the editor cannot resolve here.
 */
export const rowFields = (
  spec: Record<string, unknown>,
  defsRoot: Record<string, unknown>,
  classes: readonly unknown[],
): string[] | 'not-objects' | null => {
  const items = spec.items;
  if (!items || typeof items !== 'object') return 'not-objects';
  const resolved = derefLocal(items, defsRoot);
  if (resolved.properties && typeof resolved.properties === 'object') return Object.keys(resolved.properties as object);
  const ref = (items as Record<string, unknown>).$ref;
  if (typeof ref !== 'string') return 'not-objects';
  const name = ref.replace('#/$defs/', '');
  const target = classes.find((c) => c && typeof c === 'object' && (c as Record<string, unknown>).name === name);
  if (!target) return null;
  return Object.keys(readShape(target as Record<string, unknown>).properties);
};

/**
 * Why each `x-aws-idp-row-key` on this class would be rejected, mirroring
 * `IDPConfig.validate_row_keys` (#2857). Lenient where the backend could not judge
 * from what is here either: rows whose fields cannot be resolved are not reported.
 * Both are tested against one case table,
 * `lib/idp_common_pkg/tests/unit/config/fixtures/row_key_rule_cases.json`; add a
 * case there when the rule changes.
 */
const rowKeyErrors = (cls: Record<string, unknown>, classes: readonly unknown[], intl: IntlShape): SchemaValidationError[] => {
  const errors: SchemaValidationError[] = [];
  const { properties, defsRoot } = readShape(cls);
  const isDocumentClass = Boolean(cls['x-aws-idp-document-type']);
  let keyed = false;
  for (const [field, raw] of Object.entries(properties)) {
    if (!raw || typeof raw !== 'object') continue;
    const spec = derefLocal(raw, defsRoot);
    // Anywhere below the property itself is a nested list, which the merge does not read.
    const { [X_AWS_IDP_ROW_KEY]: _own, ...below } = spec;
    if (hasRowKey(below)) {
      errors.push({ path: `/attributes/properties/${field}`, message: intl.formatMessage(rowKeyMessages.nested, { field }) });
    }
    if (!(X_AWS_IDP_ROW_KEY in spec)) continue;
    keyed = true;
    if (!isDocumentClass) {
      // A class that is not a document type is a row class, so its lists are nested.
      errors.push({
        path: `/attributes/properties/${field}/${X_AWS_IDP_ROW_KEY}`,
        message: intl.formatMessage(rowKeyMessages.nested, { field }),
      });
      continue;
    }
    const declared = spec[X_AWS_IDP_ROW_KEY];
    const path = `/attributes/properties/${field}/${X_AWS_IDP_ROW_KEY}`;
    const names = typeof declared === 'string' ? [declared] : declared;
    if (!Array.isArray(names) || names.length === 0 || !names.every((n) => typeof n === 'string' && n.length > 0)) {
      errors.push({ path, message: intl.formatMessage(rowKeyMessages.notFieldNames, { field }) });
      continue;
    }
    if (spec.type !== 'array') {
      errors.push({ path, message: intl.formatMessage(rowKeyMessages.notAList, { field }) });
      continue;
    }
    const available = rowFields(spec, defsRoot, classes);
    if (available === null) continue;
    if (available === 'not-objects') {
      errors.push({ path, message: intl.formatMessage(rowKeyMessages.notObjects, { field }) });
      continue;
    }
    const unknown = (names as string[]).filter((n) => !available.includes(n));
    if (unknown.length > 0) {
      errors.push({
        path,
        message: intl.formatMessage(rowKeyMessages.unknownFields, {
          field,
          fields: unknown.join(', '),
          available: [...available].sort().join(', '),
        }),
      });
    }
  }
  // A `$defs` entry: its own key is read only when a top-level property references
  // it directly, and a key anywhere inside it is nested. Mirrors the backend's walk.
  const defs = defsRoot.$defs;
  if (defs && typeof defs === 'object') {
    const topRefs = new Set(
      Object.values(properties)
        .map((p) => (p && typeof p === 'object' ? (p as Record<string, unknown>).$ref : undefined))
        .filter((r): r is string => typeof r === 'string')
        .map((r) => r.split('/').pop() as string),
    );
    for (const [name, def] of Object.entries(defs as Record<string, unknown>)) {
      if (!def || typeof def !== 'object') continue;
      const { [X_AWS_IDP_ROW_KEY]: own, ...inside } = def as Record<string, unknown>;
      if ((own !== undefined && !topRefs.has(name)) || hasRowKey(inside)) {
        errors.push({ path: `/$defs/${name}`, message: intl.formatMessage(rowKeyMessages.nested, { field: name }) });
      }
    }
  }
  if (keyed && isDocumentClass && isTruthyFlag(cls[X_AWS_IDP_MULTI_INSTANCE])) {
    errors.push({ path: `/${X_AWS_IDP_MULTI_INSTANCE}`, message: intl.formatMessage(rowKeyMessages.multiInstance) });
  }
  return errors;
};

/** Whether a row key appears anywhere inside a schema node. */
const hasRowKey = (node: unknown): boolean => {
  if (Array.isArray(node)) return node.some(hasRowKey);
  if (!node || typeof node !== 'object') return false;
  const obj = node as Record<string, unknown>;
  return X_AWS_IDP_ROW_KEY in obj || Object.values(obj).some(hasRowKey);
};

export const validateIdpClassExtensions = (
  schema: unknown,
  classes: readonly unknown[] = [],
  intl: IntlShape = english(),
): SchemaValidationError[] => {
  if (!schema || typeof schema !== 'object') return [];
  const cls = schema as Record<string, unknown>;
  const errors: SchemaValidationError[] = rowKeyErrors(cls, classes, intl);
  // A local reference that names nothing: the backend passes it through as it is, so
  // the fields behind it reach extraction with no shape. Refused on save. A non-local
  // reference is only warned about in the inspector (SchemaInspector), because the
  // backend does not refuse one either and a schema may carry it on purpose.
  for (const unresolved of unresolvedRefs(cls, classes)) {
    if (unresolved.kind !== 'dangling') continue;
    errors.push({
      path: unresolved.path,
      message: intl.formatMessage(refMessages.dangling, {
        className: String(cls.name || cls.$id || cls['x-aws-idp-document-type'] || ''),
        ref: unresolved.ref,
        location: unresolved.path,
      }),
    });
  }
  const { properties } = readShape(cls);

  const designated = cls[X_AWS_IDP_INSTANCE_ARRAY];
  const multi = isTruthyFlag(cls[X_AWS_IDP_MULTI_INSTANCE]);

  // The synthesized wrapper legitimately carries BOTH keys. It is produced at
  // runtime and never stored, but rejecting a schema the pipeline itself emits
  // would be a nasty trap for anyone who round-trips one.
  const isWrapper = multi && Object.keys(properties).length === 1 && 'instances' in properties;
  // The row-key errors still stand: the backend refuses them on a wrapper too.
  if (isWrapper) return errors;

  const hasDesignation = designated !== undefined && designated !== null && designated !== '';

  if (multi && hasDesignation) {
    errors.push({
      path: `/${X_AWS_IDP_MULTI_INSTANCE}`,
      message: intl.formatMessage(instanceArrayMessages.bothSet),
    });
  }

  if (multi && 'instances' in properties) {
    errors.push({
      path: `/${X_AWS_IDP_MULTI_INSTANCE}`,
      message: intl.formatMessage(instanceArrayMessages.instancesShadowed),
    });
  }

  if (typeof designated === 'string' && designated !== '') {
    const problem = designationProblem(cls, designated, intl);
    if (problem) {
      errors.push({ path: `/${X_AWS_IDP_INSTANCE_ARRAY}`, message: problem });
    }
  } else if (hasDesignation) {
    errors.push({
      path: `/${X_AWS_IDP_INSTANCE_ARRAY}`,
      message: intl.formatMessage(instanceArrayMessages.notAName),
    });
  }

  return errors;
};
