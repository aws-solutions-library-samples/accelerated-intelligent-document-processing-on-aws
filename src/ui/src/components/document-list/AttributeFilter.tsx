// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useMemo, useState } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { Box, Button, Input, Select, SpaceBetween, StatusIndicator } from '@cloudscape-design/components';

import { parseAttributeValue, type AttributeValue, type AttributeValueType } from '../../hooks/use-config-attribute-mappings';
import type { AttributeLookupResult } from '../../hooks/use-attribute-lookup';
import { LOOKUP_PAGE_SIZE, MAX_LOOKUP_PAGES } from '../../hooks/use-attribute-lookup';

/**
 * The document list's filter by a caller-supplied document attribute (#1851).
 *
 * Offered only for the keys the stack indexes, and only to the groups the lookup
 * API accepts. The matches narrow the documents already loaded for the chosen time
 * period; a match outside that period is counted, not shown.
 */

const messages = defineMessages<{
  keyPlaceholder: NoMessageValues;
  keyAriaLabel: NoMessageValues;
  keysLoading: NoMessageValues;
  keysFailed: NoMessageValues;
  keysRetry: NoMessageValues;
  typeAriaLabel: NoMessageValues;
  typeString: NoMessageValues;
  typeNumber: NoMessageValues;
  typeBoolean: NoMessageValues;
  valuePlaceholder: NoMessageValues;
  valueAriaLabel: NoMessageValues;
  apply: NoMessageValues;
  clear: NoMessageValues;
  looking: NoMessageValues;
  failed: NoMessageValues;
  active: { readonly key: string; readonly value: string };
  outside: { readonly count: number };
  truncated: { readonly count: number };
}>({
  keyPlaceholder: {
    id: 'documents.list.attributeFilter.keyPlaceholder',
    defaultMessage: 'Attribute',
    description: 'Placeholder of the selector, above the Document List, that chooses the document attribute key to filter by.',
  },
  keyAriaLabel: {
    id: 'documents.list.attributeFilter.keyAriaLabel',
    defaultMessage: 'Attribute key to filter by',
    description: 'Screen-reader label of the attribute key selector above the Document List.',
  },
  keysLoading: {
    id: 'documents.list.attributeFilter.keysLoading',
    defaultMessage: 'Loading attribute keys',
    description: 'Shown in the attribute key selector while the indexed attribute keys load.',
  },
  keysFailed: {
    id: 'documents.list.attributeFilter.keysFailed',
    defaultMessage: 'The attribute keys could not be loaded.',
    description: 'Error in the attribute key selector when the list of indexed attribute keys fails to load.',
  },
  keysRetry: {
    id: 'documents.list.attributeFilter.keysRetry',
    defaultMessage: 'Retry',
    description: 'Button in the attribute key selector that loads the indexed attribute keys again after a failure.',
  },
  typeAriaLabel: {
    id: 'documents.list.attributeFilter.typeAriaLabel',
    defaultMessage: 'Value type',
    description:
      'Screen-reader label of the value type selector of the attribute filter. Values are typed, so the text 1 and the number 1 differ.',
  },
  typeString: {
    id: 'documents.list.attributeFilter.type.string',
    defaultMessage: 'Text',
    description: 'Value type option of the attribute filter: the attribute value is text.',
  },
  typeNumber: {
    id: 'documents.list.attributeFilter.type.number',
    defaultMessage: 'Number',
    description: 'Value type option of the attribute filter: the attribute value is a number.',
  },
  typeBoolean: {
    id: 'documents.list.attributeFilter.type.boolean',
    defaultMessage: 'True or false',
    description: 'Value type option of the attribute filter: the attribute value is a boolean.',
  },
  valuePlaceholder: {
    id: 'documents.list.attributeFilter.valuePlaceholder',
    defaultMessage: 'Value',
    description: 'Placeholder of the attribute value field of the attribute filter above the Document List.',
  },
  valueAriaLabel: {
    id: 'documents.list.attributeFilter.valueAriaLabel',
    defaultMessage: 'Attribute value to filter by',
    description: 'Screen-reader label of the attribute value field of the attribute filter.',
  },
  apply: {
    id: 'documents.list.attributeFilter.apply',
    defaultMessage: 'Filter',
    description: 'Button that applies the attribute filter to the Document List.',
  },
  clear: {
    id: 'documents.list.attributeFilter.clear',
    defaultMessage: 'Clear attribute filter',
    description: 'Button that removes the attribute filter from the Document List.',
  },
  looking: {
    id: 'documents.list.attributeFilter.looking',
    defaultMessage: 'Finding documents with this attribute',
    description: 'Status line under the attribute filter while the lookup runs.',
  },
  failed: {
    id: 'documents.list.attributeFilter.failed',
    defaultMessage: 'The attribute lookup failed. Try again.',
    description: 'Error under the attribute filter when looking documents up by attribute fails.',
  },
  active: {
    id: 'documents.list.attributeFilter.active',
    defaultMessage: 'Showing documents whose attribute {key} is {value}.',
    description: 'Status line under the attribute filter while it is applied. {key} is the attribute key and {value} the value, as typed.',
  },
  outside: {
    id: 'documents.list.attributeFilter.outside',
    defaultMessage:
      '{count, plural, one {# matching document is} other {# matching documents are}} outside the loaded time period. Widen the range with Load to include them.',
    description:
      'Status line under the attribute filter when some matching documents were not loaded. {count} is how many. "Load" is the button that chooses the period.',
  },
  truncated: {
    id: 'documents.list.attributeFilter.truncated',
    defaultMessage: 'Only the first {count, number} matches were read. Use the CLI or SDK lookup to list them all.',
    description:
      'Status line under the attribute filter when the lookup stopped at its limit. {count} is how many matches were read at most.',
  },
});

export interface AttributeFilterProps {
  indexedKeys: string[];
  keysLoading: boolean;
  keysFailed: boolean;
  onRetryKeys: () => void;
  result: AttributeLookupResult | null;
  loading: boolean;
  failed: boolean;
  onApply: (key: string, value: AttributeValue) => void;
  onClear: () => void;
  /** Matches the lookup returned that are not among the loaded documents. */
  outsideCount: number;
  disabled?: boolean;
}

const AttributeFilter = ({
  indexedKeys,
  keysLoading,
  keysFailed,
  onRetryKeys,
  result,
  loading,
  failed,
  onApply,
  onClear,
  outsideCount,
  disabled,
}: AttributeFilterProps): React.JSX.Element | null => {
  const intl = useIntl();
  const [key, setKey] = useState<string | null>(null);
  const [valueType, setValueType] = useState<AttributeValueType>('string');
  const [valueText, setValueText] = useState('');

  const typeOptions = useMemo(
    () => [
      { value: 'string', label: intl.formatMessage(messages.typeString) },
      { value: 'number', label: intl.formatMessage(messages.typeNumber) },
      { value: 'boolean', label: intl.formatMessage(messages.typeBoolean) },
    ],
    [intl],
  );

  // No indexed key means nothing can be looked up, so there is no filter to offer.
  if (!keysLoading && !keysFailed && indexedKeys.length === 0) return null;

  const parsed = parseAttributeValue(valueText, valueType);
  // An empty text value is a value, but almost never the one meant.
  const valueInvalid = valueText !== '' && parsed === null;
  const canApply = !!key && valueText !== '' && parsed !== null && !loading && !disabled;
  const shownValue = result ? (typeof result.value === 'string' ? result.value : JSON.stringify(result.value)) : '';

  return (
    <SpaceBetween size="xxs">
      <SpaceBetween size="xs" direction="horizontal" alignItems="center">
        <Select
          selectedOption={key ? { value: key, label: key } : null}
          onChange={({ detail }) => setKey(detail.selectedOption.value ?? null)}
          options={indexedKeys.map((k) => ({ value: k, label: k }))}
          placeholder={intl.formatMessage(messages.keyPlaceholder)}
          ariaLabel={intl.formatMessage(messages.keyAriaLabel)}
          statusType={keysLoading ? 'loading' : keysFailed ? 'error' : 'finished'}
          loadingText={intl.formatMessage(messages.keysLoading)}
          errorText={intl.formatMessage(messages.keysFailed)}
          recoveryText={intl.formatMessage(messages.keysRetry)}
          onLoadItems={({ detail }) => {
            if (detail.firstPage && keysFailed) onRetryKeys();
          }}
          disabled={disabled}
        />
        <Select
          selectedOption={typeOptions.find((o) => o.value === valueType) ?? typeOptions[0]}
          onChange={({ detail }) => setValueType((detail.selectedOption.value as AttributeValueType) ?? 'string')}
          options={typeOptions}
          ariaLabel={intl.formatMessage(messages.typeAriaLabel)}
          disabled={disabled}
        />
        <Input
          value={valueText}
          onChange={({ detail }) => setValueText(detail.value)}
          onKeyDown={({ detail }) => {
            if (detail.key === 'Enter' && canApply && key && parsed !== null) onApply(key, parsed);
          }}
          placeholder={intl.formatMessage(messages.valuePlaceholder)}
          ariaLabel={intl.formatMessage(messages.valueAriaLabel)}
          invalid={valueInvalid}
          disabled={disabled}
        />
        <Button onClick={() => key && parsed !== null && onApply(key, parsed)} disabled={!canApply} loading={loading}>
          {intl.formatMessage(messages.apply)}
        </Button>
        {result && (
          <Button variant="inline-link" onClick={onClear}>
            {intl.formatMessage(messages.clear)}
          </Button>
        )}
      </SpaceBetween>
      {loading && <StatusIndicator type="loading">{intl.formatMessage(messages.looking)}</StatusIndicator>}
      {!loading && failed && <StatusIndicator type="error">{intl.formatMessage(messages.failed)}</StatusIndicator>}
      {!loading && result && (
        <Box variant="small" color="text-body-secondary">
          <SpaceBetween size="xxxs">
            <span>{intl.formatMessage(messages.active, { key: result.key, value: shownValue })}</span>
            {outsideCount > 0 && <span>{intl.formatMessage(messages.outside, { count: outsideCount })}</span>}
            {result.truncated && <span>{intl.formatMessage(messages.truncated, { count: LOOKUP_PAGE_SIZE * MAX_LOOKUP_PAGES })}</span>}
          </SpaceBetween>
        </Box>
      )}
    </SpaceBetween>
  );
};

export default AttributeFilter;
