// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React from 'react';
import { FormField, Multiselect } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { X_AWS_IDP_ROW_KEY } from '../../../constants/schemaConstants';
import { classDefsRoot, rowFields } from '../../../utils/idpSchemaExtensions';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface RowKeyAttribute {
  type?: string;
  items?: { $ref?: string; properties?: Record<string, unknown>; [key: string]: unknown };
  [key: string]: unknown;
}

interface RowKeyClass {
  name: string;
  attributes?: { properties?: Record<string, unknown> };
  [key: string]: unknown;
}

const messages = defineMessages<{
  label: NoMessageValues;
  description: NoMessageValues;
  placeholder: NoMessageValues;
  unknownField: { readonly fields: string; readonly count: number };
}>({
  label: {
    id: 'schemaBuilder.rowKey.label',
    defaultMessage: 'Row key (optional)',
    description: 'Label of the field, shown for a list of objects in the schema builder, that picks the item fields identifying one row.',
  },
  description: {
    id: 'schemaBuilder.rowKey.description',
    defaultMessage:
      'The field or fields that identify one row, such as an award number. When Advanced extraction splits a long section into shards, rows that several shards each extracted for the same record are merged into one, keeping the first value found for each field. Without a row key the rows are kept as they are, and rows that look repeated are reported as a processing issue.',
    description: 'Help under the Row key field of a list of objects in the schema builder.',
  },
  placeholder: {
    id: 'schemaBuilder.rowKey.placeholder',
    defaultMessage: 'No row key',
    description: 'Placeholder of the Row key field in the schema builder when no field is selected.',
  },
  unknownField: {
    id: 'schemaBuilder.rowKey.unknownField',
    defaultMessage:
      '{fields} {count, plural, one {is not a field} other {are not fields}} of this list’s rows. Remove {count, plural, one {it} other {them}} or the configuration cannot be saved.',
    description:
      'Error under the Row key field in the schema builder when the stored row key names fields the list items do not declare. {fields} is a comma-separated list of field names; {count} is how many.',
  },
});

/**
 * The item field names of a list attribute, through `rowFields` in
 * `utils/idpSchemaExtensions.ts`, resolved against the selected class's `$defs` the
 * way the save check resolves them. `'not-objects'` when the rows are not objects with
 * fields, and `null` when they come through a `$ref` neither the class's `$defs` nor a
 * class of the configuration resolves: the save check does not judge a key there, so
 * neither does the field.
 */
export const rowFieldsOf = (
  attribute: RowKeyAttribute,
  availableClasses: RowKeyClass[],
  selectedClass?: RowKeyClass | null,
): string[] | 'not-objects' | null => rowFields(attribute as Record<string, unknown>, classDefsRoot(selectedClass), availableClasses);

/** The item field names of a list attribute, or none where they cannot be read (see `rowFieldsOf`). */
export const rowFieldNames = (
  attribute: RowKeyAttribute,
  availableClasses: RowKeyClass[],
  selectedClass?: RowKeyClass | null,
): string[] => {
  const fields = rowFieldsOf(attribute, availableClasses, selectedClass);
  return Array.isArray(fields) ? fields : [];
};

/** The stored row key as a list of field names. */
export const storedRowKey = (attribute: RowKeyAttribute): string[] => {
  const value = attribute[X_AWS_IDP_ROW_KEY];
  if (typeof value === 'string') return value ? [value] : [];
  if (Array.isArray(value)) return value.filter((v): v is string => typeof v === 'string' && v.length > 0);
  return [];
};

/** What to store for a selection: one name as a string, several as a list, none as undefined. */
export const rowKeyValue = (fields: string[]): string | string[] | undefined => {
  if (fields.length === 0) return undefined;
  return fields.length === 1 ? fields[0] : fields;
};

interface RowKeyFieldProps {
  attribute: RowKeyAttribute;
  availableClasses: RowKeyClass[];
  /** The class the attribute belongs to; its `$defs` resolve the rows' `$ref`. */
  selectedClass?: RowKeyClass | null;
  onUpdate: (updates: Record<string, unknown>) => void;
}

/**
 * Picks `x-aws-idp-row-key` for a top-level list of objects (#2857). Only fields the
 * rows declare are offered, because the configuration refuses a key naming any other.
 */
const RowKeyField = ({ attribute, availableClasses, selectedClass, onUpdate }: RowKeyFieldProps): React.JSX.Element | null => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  const selected = storedRowKey(attribute);
  // Shown for a list, and for any attribute still carrying a key, so it can be removed.
  if (attribute.type !== 'array' && selected.length === 0) return null;
  const resolved = attribute.type === 'array' ? rowFieldsOf(attribute, availableClasses, selectedClass) : 'not-objects';
  const fields = Array.isArray(resolved) ? resolved : [];
  if (fields.length === 0 && selected.length === 0) return null;
  // Rows that cannot be resolved here are not judged, as the save check does not.
  const unknown = resolved === null ? [] : selected.filter((f) => !fields.includes(f));
  return (
    <FormField
      label={intl.formatMessage(messages.label)}
      description={intl.formatMessage(messages.description)}
      errorText={
        unknown.length > 0 ? intl.formatMessage(messages.unknownField, { fields: unknown.join(', '), count: unknown.length }) : undefined
      }
    >
      <Multiselect
        readOnly={readOnly}
        selectedOptions={selected.map((f) => ({ label: f, value: f }))}
        onChange={({ detail }) =>
          onUpdate({ [X_AWS_IDP_ROW_KEY]: rowKeyValue(detail.selectedOptions.map((o) => o.value).filter((v): v is string => !!v)) })
        }
        options={fields.map((f) => ({ label: f, value: f }))}
        placeholder={intl.formatMessage(messages.placeholder)}
      />
    </FormField>
  );
};

export default RowKeyField;
