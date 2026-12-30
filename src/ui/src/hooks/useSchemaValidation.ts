import { useState, useCallback, useContext } from 'react';
import { IntlContext, defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

type IntlShapeOrNull = IntlShape | null;
import { SchemaValidationError } from '../types/common';
import { getErrorMessage } from '../utils/errorUtils';
import { english, validateIdpClassExtensions } from '../utils/idpSchemaExtensions';

/**
 * The checks below produce the text the schema builder shows as a class's validation errors
 * and as the reason a class cannot be saved. The "must be ..." wording of the class shape check
 * is the wording Ajv reports for the same JSON Schema (`useSchemaValidation.classShape.test.ts`
 * compares them in English). JSON Schema keywords (minLength, exclusiveMinimum, $ref ...) stay
 * as they are inside the messages.
 */
const messages = defineMessages<{
  mustBeObject: NoMessageValues;
  mustBeString: NoMessageValues;
  missingRequired: { readonly property: string };
  unknownError: NoMessageValues;
  attributeNotObject: NoMessageValues;
  attributeNoType: NoMessageValues;
  minLengthAboveMax: NoMessageValues;
  minimumAndExclusive: NoMessageValues;
  maximumAndExclusive: NoMessageValues;
  minimumAboveMaximum: NoMessageValues;
  minItemsAboveMax: NoMessageValues;
  minContainsAboveMax: NoMessageValues;
  minPropertiesAboveMax: NoMessageValues;
  constAndEnum: NoMessageValues;
  readOnlyAndWriteOnly: NoMessageValues;
  circularReference: { readonly chain: string };
  undefinedClass: { readonly className: string };
}>({
  mustBeObject: {
    id: 'schemaBuilder.validation.mustBeObject',
    defaultMessage: 'must be object',
    description:
      'Validation error in the schema builder, in the list of problems that stop a class from being saved, when a class (or its attributes) is not a JSON object. The wording matches the Ajv JSON Schema validator.',
  },
  mustBeString: {
    id: 'schemaBuilder.validation.mustBeString',
    defaultMessage: 'must be string',
    description:
      "Validation error in the schema builder, in the list of problems that stop a class from being saved, when a class's name or description is not text. The wording matches the Ajv JSON Schema validator.",
  },
  missingRequired: {
    id: 'schemaBuilder.validation.missingRequired',
    defaultMessage: "must have required property ''{property}''",
    description:
      'Validation error in the schema builder, in the list of problems that stop a class from being saved, when a class lacks a required property. {property} is the property name as stored (name or attributes). The wording matches the Ajv JSON Schema validator.',
  },
  unknownError: {
    id: 'schemaBuilder.validation.unknownError',
    defaultMessage: 'Unknown validation error',
    description: 'Validation error in the schema builder shown when checking a class failed for a reason that gave no message.',
  },
  attributeNotObject: {
    id: 'schemaBuilder.validation.attributeNotObject',
    defaultMessage: 'Attribute must be an object',
    description: 'Validation error in the schema builder when an attribute definition is not a JSON object.',
  },
  attributeNoType: {
    id: 'schemaBuilder.validation.attributeNoType',
    defaultMessage: 'Attribute must have a type, $ref, or composition keyword',
    description:
      'Validation error in the schema builder when an attribute has no type, no $ref reference and no composition keyword (oneOf, anyOf, allOf). $ref is a JSON Schema keyword.',
  },
  minLengthAboveMax: {
    id: 'schemaBuilder.validation.minLengthAboveMax',
    defaultMessage: 'minLength cannot be greater than maxLength',
    description:
      'Validation error in the schema builder when a text attribute has a minimum length above its maximum length. minLength and maxLength are JSON Schema keywords.',
  },
  minimumAndExclusive: {
    id: 'schemaBuilder.validation.minimumAndExclusive',
    defaultMessage: 'Cannot have both minimum and exclusiveMinimum',
    description:
      'Validation error in the schema builder when a number attribute sets both minimum and exclusiveMinimum, which are JSON Schema keywords.',
  },
  maximumAndExclusive: {
    id: 'schemaBuilder.validation.maximumAndExclusive',
    defaultMessage: 'Cannot have both maximum and exclusiveMaximum',
    description:
      'Validation error in the schema builder when a number attribute sets both maximum and exclusiveMaximum, which are JSON Schema keywords.',
  },
  minimumAboveMaximum: {
    id: 'schemaBuilder.validation.minimumAboveMaximum',
    defaultMessage: 'minimum cannot be greater than maximum',
    description:
      'Validation error in the schema builder when a number attribute has a minimum above its maximum. minimum and maximum are JSON Schema keywords.',
  },
  minItemsAboveMax: {
    id: 'schemaBuilder.validation.minItemsAboveMax',
    defaultMessage: 'minItems cannot be greater than maxItems',
    description:
      'Validation error in the schema builder when a list attribute has a minimum item count above its maximum. minItems and maxItems are JSON Schema keywords.',
  },
  minContainsAboveMax: {
    id: 'schemaBuilder.validation.minContainsAboveMax',
    defaultMessage: 'minContains cannot be greater than maxContains',
    description:
      'Validation error in the schema builder when a list attribute has minContains above maxContains, which are JSON Schema keywords.',
  },
  minPropertiesAboveMax: {
    id: 'schemaBuilder.validation.minPropertiesAboveMax',
    defaultMessage: 'minProperties cannot be greater than maxProperties',
    description:
      'Validation error in the schema builder when an object attribute has minProperties above maxProperties, which are JSON Schema keywords.',
  },
  constAndEnum: {
    id: 'schemaBuilder.validation.constAndEnum',
    defaultMessage: 'Cannot have both const and enum',
    description: 'Validation error in the schema builder when an attribute sets both const and enum, which are JSON Schema keywords.',
  },
  readOnlyAndWriteOnly: {
    id: 'schemaBuilder.validation.readOnlyAndWriteOnly',
    defaultMessage: 'Cannot be both readOnly and writeOnly',
    description:
      'Validation error in the schema builder when an attribute is marked both readOnly and writeOnly, which are JSON Schema keywords.',
  },
  circularReference: {
    id: 'schemaBuilder.validation.circularReference',
    defaultMessage: 'Circular reference detected: {chain}',
    description:
      'Validation error in the schema builder when a class refers back to itself through references. {chain} is the chain of class names joined with arrows, as stored.',
  },
  undefinedClass: {
    id: 'schemaBuilder.validation.undefinedClass',
    defaultMessage: 'Reference to undefined class: {className}',
    description:
      'Validation error in the schema builder when an attribute refers to a class that does not exist. {className} is the missing class name, as stored.',
  },
});

interface ValidatableAttribute {
  type?: string;
  $ref?: string;
  oneOf?: unknown[];
  anyOf?: unknown[];
  allOf?: unknown[];
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  minItems?: number;
  maxItems?: number;
  minContains?: number;
  maxContains?: number;
  minProperties?: number;
  maxProperties?: number;
  const?: unknown;
  enum?: unknown[];
  readOnly?: boolean;
  writeOnly?: boolean;
  [key: string]: unknown;
}

interface SchemaNode {
  $ref?: string;
  properties?: Record<string, SchemaNode>;
  items?: SchemaNode;
  [key: string]: unknown;
}

interface ValidationResult {
  valid: boolean;
  errors: SchemaValidationError[];
}

interface UseSchemaValidationReturn {
  validateSchema: (schema: unknown, classes?: readonly unknown[]) => ValidationResult;
  validateAttribute: (attribute: unknown) => ValidationResult;
  detectCircularReferences: (schema: unknown, visited?: Set<string>, path?: string[]) => SchemaValidationError[];
  validateReferences: (schema: unknown, availableClasses?: Array<{ name: string }>) => SchemaValidationError[];
  validationErrors: SchemaValidationError[];
  clearErrors: () => void;
}

/**
 * The shape every document class must have before the IDP-specific checks run:
 * an object whose `name` is a string, whose `attributes` is an object, and whose
 * optional `description` is a string. Anything else is allowed.
 *
 * Written as plain code rather than compiled by Ajv because Ajv compiles each
 * schema with `new Function`, which the Web UI's Content-Security-Policy refuses
 * (its `script-src` carries no `'unsafe-eval'`). Under that policy `ajv.compile`
 * throws and every class would be reported invalid. The paths, keywords and
 * messages are the ones Ajv reports for the equivalent JSON Schema;
 * `useSchemaValidation.classShape.test.ts` compares the two over a set of inputs,
 * so a change here that diverges from Ajv fails there.
 */
const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

export const validateClassShape = (data: unknown, intl: IntlShape = english()): SchemaValidationError[] => {
  if (!isPlainObject(data)) {
    return [{ path: '/', message: intl.formatMessage(messages.mustBeObject), keyword: 'type' }];
  }
  const errors: SchemaValidationError[] = [];
  for (const required of ['name', 'attributes']) {
    if (data[required] === undefined) {
      errors.push({ path: '/', message: intl.formatMessage(messages.missingRequired, { property: required }), keyword: 'required' });
    }
  }
  if (data.name !== undefined && typeof data.name !== 'string') {
    errors.push({ path: '/name', message: intl.formatMessage(messages.mustBeString), keyword: 'type' });
  }
  if (data.description !== undefined && typeof data.description !== 'string') {
    errors.push({ path: '/description', message: intl.formatMessage(messages.mustBeString), keyword: 'type' });
  }
  if (data.attributes !== undefined && !isPlainObject(data.attributes)) {
    errors.push({ path: '/attributes', message: intl.formatMessage(messages.mustBeObject), keyword: 'type' });
  }
  return errors;
};

export const useSchemaValidation = (): UseSchemaValidationReturn => {
  const [validationErrors, setSchemaValidationErrors] = useState<SchemaValidationError[]>([]);

  // The UI locale's formatter when there is a provider, so the save check speaks the
  // user's language; without one (a bare hook test) the messages fall back to English.
  const intl = useContext(IntlContext) as IntlShapeOrNull;
  const validateSchema = useCallback(
    (schema: unknown, classes: readonly unknown[] = []): ValidationResult => {
      try {
        const shapeErrors = validateClassShape(schema, intl ?? undefined);

        // The other classes resolve a list's `$ref`'d row class for the row-key check.
        const idpErrors = validateIdpClassExtensions(schema, classes, intl ?? undefined);

        if (shapeErrors.length > 0) {
          return { valid: false, errors: [...shapeErrors, ...idpErrors] };
        }

        if (idpErrors.length > 0) {
          return { valid: false, errors: idpErrors };
        }

        return { valid: true, errors: [] };
      } catch (error) {
        const f = intl ?? english();
        const errorMessage = error instanceof Error ? getErrorMessage(error, f) : f.formatMessage(messages.unknownError);
        const errors = [{ path: '/', message: errorMessage }];
        return { valid: false, errors };
      }
    },
    [intl],
  );

  const validateAttribute = useCallback(
    (attribute: unknown): ValidationResult => {
      const f = intl ?? english();
      const errors: SchemaValidationError[] = [];

      if (!attribute || typeof attribute !== 'object') {
        return { valid: false, errors: [{ path: '/', message: f.formatMessage(messages.attributeNotObject) }] };
      }

      const attr = attribute as ValidatableAttribute;

      if (!attr.type && !attr.$ref && !attr.oneOf && !attr.anyOf && !attr.allOf) {
        errors.push({ path: '/', message: f.formatMessage(messages.attributeNoType) });
      }

      if (attr.type === 'string') {
        if (attr.minLength !== undefined && attr.maxLength !== undefined) {
          if (attr.minLength > attr.maxLength) {
            errors.push({ path: '/minLength', message: f.formatMessage(messages.minLengthAboveMax) });
          }
        }
      }

      if (attr.type === 'number' || attr.type === 'integer') {
        if (attr.minimum !== undefined && attr.exclusiveMinimum !== undefined) {
          errors.push({ path: '/minimum', message: f.formatMessage(messages.minimumAndExclusive) });
        }
        if (attr.maximum !== undefined && attr.exclusiveMaximum !== undefined) {
          errors.push({ path: '/maximum', message: f.formatMessage(messages.maximumAndExclusive) });
        }
        if (attr.minimum !== undefined && attr.maximum !== undefined) {
          if (attr.minimum > attr.maximum) {
            errors.push({ path: '/minimum', message: f.formatMessage(messages.minimumAboveMaximum) });
          }
        }
      }

      if (attr.type === 'array') {
        if (attr.minItems !== undefined && attr.maxItems !== undefined) {
          if (attr.minItems > attr.maxItems) {
            errors.push({ path: '/minItems', message: f.formatMessage(messages.minItemsAboveMax) });
          }
        }
        if (attr.minContains !== undefined && attr.maxContains !== undefined) {
          if (attr.minContains > attr.maxContains) {
            errors.push({ path: '/minContains', message: f.formatMessage(messages.minContainsAboveMax) });
          }
        }
      }

      if (attr.type === 'object') {
        if (attr.minProperties !== undefined && attr.maxProperties !== undefined) {
          if (attr.minProperties > attr.maxProperties) {
            errors.push({ path: '/minProperties', message: f.formatMessage(messages.minPropertiesAboveMax) });
          }
        }
      }

      if (attr.const !== undefined && attr.enum !== undefined) {
        errors.push({ path: '/const', message: f.formatMessage(messages.constAndEnum) });
      }

      if (attr.readOnly && attr.writeOnly) {
        errors.push({ path: '/readOnly', message: f.formatMessage(messages.readOnlyAndWriteOnly) });
      }

      return {
        valid: errors.length === 0,
        errors,
      };
    },
    [intl],
  );

  const detectCircularReferences = useCallback(
    (schema: unknown, visited: Set<string> = new Set(), path: string[] = []): SchemaValidationError[] => {
      if (!schema || typeof schema !== 'object') return [];

      const obj = schema as SchemaNode;
      const errors: SchemaValidationError[] = [];

      if (obj.$ref) {
        const refName = obj.$ref.replace('#/$defs/', '');

        if (visited.has(refName)) {
          errors.push({
            path: `/${path.join('/')}`,
            message: (intl ?? english()).formatMessage(messages.circularReference, { chain: [...visited, refName].join(' -> ') }),
            keyword: 'circular-ref',
          });
          return errors;
        }

        return errors;
      }

      if (obj.properties) {
        Object.entries(obj.properties).forEach(([propName, propSchema]: [string, SchemaNode]) => {
          if (propSchema.$ref) {
            const newVisited = new Set([...visited, path.join('/')]);
            errors.push(...detectCircularReferences(propSchema, newVisited, [...path, propName]));
          }

          if (propSchema.properties) {
            errors.push(...detectCircularReferences(propSchema, visited, [...path, propName]));
          }

          if (propSchema.items) {
            errors.push(...detectCircularReferences(propSchema.items, visited, [...path, propName, 'items']));
          }
        });
      }

      return errors;
    },
    [intl],
  );

  const validateReferences = useCallback(
    (schema: unknown, availableClasses: Array<{ name: string }> = []): SchemaValidationError[] => {
      const errors: SchemaValidationError[] = [];
      const classNames = new Set(availableClasses.map((cls) => cls.name));

      const checkRef = (ref: string, path: string) => {
        const className = ref.replace('#/$defs/', '');
        if (!classNames.has(className)) {
          errors.push({
            path,
            message: (intl ?? english()).formatMessage(messages.undefinedClass, { className }),
            keyword: 'invalid-ref',
          });
        }
      };

      const traverse = (obj: unknown, path: string[] = []) => {
        if (!obj || typeof obj !== 'object') return;

        const o = obj as SchemaNode;

        if (o.$ref) {
          checkRef(o.$ref, `/${path.join('/')}`);
        }

        if (o.properties) {
          Object.entries(o.properties).forEach(([propName, propSchema]: [string, SchemaNode]) => {
            traverse(propSchema, [...path, propName]);
          });
        }

        if (o.items) {
          traverse(o.items, [...path, 'items']);
        }
      };

      traverse(schema);

      return errors;
    },
    [intl],
  );

  const clearErrors = useCallback((): void => {
    setSchemaValidationErrors([]);
  }, []);

  return {
    validateSchema,
    validateAttribute,
    detectCircularReferences,
    validateReferences,
    validationErrors,
    clearErrors,
  };
};
