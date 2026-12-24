import { useState, useCallback, useContext } from 'react';
import { IntlContext, type IntlShape } from 'react-intl';

type IntlShapeOrNull = IntlShape | null;
import { SchemaValidationError } from '../types/common';
import { validateIdpClassExtensions } from '../utils/idpSchemaExtensions';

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

export const validateClassShape = (data: unknown): SchemaValidationError[] => {
  if (!isPlainObject(data)) {
    return [{ path: '/', message: 'must be object', keyword: 'type' }];
  }
  const errors: SchemaValidationError[] = [];
  for (const required of ['name', 'attributes']) {
    if (data[required] === undefined) {
      errors.push({ path: '/', message: `must have required property '${required}'`, keyword: 'required' });
    }
  }
  if (data.name !== undefined && typeof data.name !== 'string') {
    errors.push({ path: '/name', message: 'must be string', keyword: 'type' });
  }
  if (data.description !== undefined && typeof data.description !== 'string') {
    errors.push({ path: '/description', message: 'must be string', keyword: 'type' });
  }
  if (data.attributes !== undefined && !isPlainObject(data.attributes)) {
    errors.push({ path: '/attributes', message: 'must be object', keyword: 'type' });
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
        const shapeErrors = validateClassShape(schema);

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
        const errorMessage = error instanceof Error ? error.message : 'Unknown validation error';
        const errors = [{ path: '/', message: errorMessage }];
        return { valid: false, errors };
      }
    },
    [intl],
  );

  const validateAttribute = useCallback((attribute: unknown): ValidationResult => {
    const errors: SchemaValidationError[] = [];

    if (!attribute || typeof attribute !== 'object') {
      return { valid: false, errors: [{ path: '/', message: 'Attribute must be an object' }] };
    }

    const attr = attribute as ValidatableAttribute;

    if (!attr.type && !attr.$ref && !attr.oneOf && !attr.anyOf && !attr.allOf) {
      errors.push({ path: '/', message: 'Attribute must have a type, $ref, or composition keyword' });
    }

    if (attr.type === 'string') {
      if (attr.minLength !== undefined && attr.maxLength !== undefined) {
        if (attr.minLength > attr.maxLength) {
          errors.push({ path: '/minLength', message: 'minLength cannot be greater than maxLength' });
        }
      }
    }

    if (attr.type === 'number' || attr.type === 'integer') {
      if (attr.minimum !== undefined && attr.exclusiveMinimum !== undefined) {
        errors.push({ path: '/minimum', message: 'Cannot have both minimum and exclusiveMinimum' });
      }
      if (attr.maximum !== undefined && attr.exclusiveMaximum !== undefined) {
        errors.push({ path: '/maximum', message: 'Cannot have both maximum and exclusiveMaximum' });
      }
      if (attr.minimum !== undefined && attr.maximum !== undefined) {
        if (attr.minimum > attr.maximum) {
          errors.push({ path: '/minimum', message: 'minimum cannot be greater than maximum' });
        }
      }
    }

    if (attr.type === 'array') {
      if (attr.minItems !== undefined && attr.maxItems !== undefined) {
        if (attr.minItems > attr.maxItems) {
          errors.push({ path: '/minItems', message: 'minItems cannot be greater than maxItems' });
        }
      }
      if (attr.minContains !== undefined && attr.maxContains !== undefined) {
        if (attr.minContains > attr.maxContains) {
          errors.push({ path: '/minContains', message: 'minContains cannot be greater than maxContains' });
        }
      }
    }

    if (attr.type === 'object') {
      if (attr.minProperties !== undefined && attr.maxProperties !== undefined) {
        if (attr.minProperties > attr.maxProperties) {
          errors.push({ path: '/minProperties', message: 'minProperties cannot be greater than maxProperties' });
        }
      }
    }

    if (attr.const !== undefined && attr.enum !== undefined) {
      errors.push({ path: '/const', message: 'Cannot have both const and enum' });
    }

    if (attr.readOnly && attr.writeOnly) {
      errors.push({ path: '/readOnly', message: 'Cannot be both readOnly and writeOnly' });
    }

    return {
      valid: errors.length === 0,
      errors,
    };
  }, []);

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
            message: `Circular reference detected: ${[...visited, refName].join(' -> ')}`,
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
    [],
  );

  const validateReferences = useCallback((schema: unknown, availableClasses: Array<{ name: string }> = []): SchemaValidationError[] => {
    const errors: SchemaValidationError[] = [];
    const classNames = new Set(availableClasses.map((cls) => cls.name));

    const checkRef = (ref: string, path: string) => {
      const className = ref.replace('#/$defs/', '');
      if (!classNames.has(className)) {
        errors.push({
          path,
          message: `Reference to undefined class: ${className}`,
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
  }, []);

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
