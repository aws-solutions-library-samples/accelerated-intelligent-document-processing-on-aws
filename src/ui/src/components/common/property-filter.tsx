// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * What every Cloudscape PropertyFilter in the app needs from the app: its strings, and a date
 * form for a date property's value.
 *
 * Under `en` the Cloudscape provider carries no messages, so without these the filter's menus,
 * buttons and screen-reader labels would be blank; under `fr-CA` an explicit `i18nStrings`
 * beats Cloudscape's own bundle, so the French is written here too (see src/i18n/README.md).
 */

import React, { useMemo } from 'react';
import { Calendar, DateInput, SpaceBetween } from '@cloudscape-design/components';
import type { PropertyFilterProps } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

type TokenValues = { readonly token: string };

const messages = defineMessages<{
  dismiss: NoMessageValues;
  clear: NoMessageValues;
  values: NoMessageValues;
  properties: NoMessageValues;
  operators: NoMessageValues;
  and: NoMessageValues;
  or: NoMessageValues;
  lessThan: NoMessageValues;
  lessThanOrEqual: NoMessageValues;
  greaterThan: NoMessageValues;
  greaterThanOrEqual: NoMessageValues;
  contains: NoMessageValues;
  doesNotContain: NoMessageValues;
  equals: NoMessageValues;
  doesNotEqual: NoMessageValues;
  startsWith: NoMessageValues;
  doesNotStartWith: NoMessageValues;
  editFilter: NoMessageValues;
  property: NoMessageValues;
  operator: NoMessageValues;
  value: NoMessageValues;
  cancel: NoMessageValues;
  apply: NoMessageValues;
  allProperties: NoMessageValues;
  showMore: NoMessageValues;
  showFewer: NoMessageValues;
  clearFilters: NoMessageValues;
  operation: NoMessageValues;
  removeFilter: NoMessageValues;
  removeFilterFromGroup: NoMessageValues;
  addNewFilter: NoMessageValues;
  addFilterActions: NoMessageValues;
  removeToken: TokenValues;
  tokenActions: TokenValues;
  addTokenToGroup: TokenValues;
  editGroup: { readonly tokens: string };
  useText: { readonly text: string };
  formatToken: { readonly operator: string; readonly property: string; readonly value: string };
  valuesOf: { readonly property: string };
  date: NoMessageValues;
  datePlaceholder: NoMessageValues;
  nextMonth: NoMessageValues;
  previousMonth: NoMessageValues;
  today: NoMessageValues;
}>({
  dismiss: {
    id: 'common.propertyFilter.dismiss',
    defaultMessage: 'Dismiss',
    description: 'Screen-reader label of the button that closes the filter suggestions of a table filter.',
  },
  clear: {
    id: 'common.propertyFilter.clear',
    defaultMessage: 'Clear',
    description: 'Screen-reader label of the button that clears the text typed into a table filter.',
  },
  values: {
    id: 'common.propertyFilter.values',
    defaultMessage: 'Values',
    description: 'Heading over the values suggested in a table filter.',
  },
  properties: {
    id: 'common.propertyFilter.properties',
    defaultMessage: 'Properties',
    description: 'Heading over the columns a table filter can filter on, in its suggestions.',
  },
  operators: {
    id: 'common.propertyFilter.operators',
    defaultMessage: 'Operators',
    description: 'Heading over the comparison operators (equals, contains, …) suggested in a table filter.',
  },
  and: {
    id: 'common.propertyFilter.and',
    defaultMessage: 'and',
    description: 'Joins two filters of a table filter: a row must match both. Lower case, shown between filters.',
  },
  or: {
    id: 'common.propertyFilter.or',
    defaultMessage: 'or',
    description: 'Joins two filters of a table filter: a row may match either. Lower case, shown between filters.',
  },
  lessThan: { id: 'common.propertyFilter.lessThan', defaultMessage: 'Less than', description: 'Comparison operator of a table filter.' },
  lessThanOrEqual: {
    id: 'common.propertyFilter.lessThanOrEqual',
    defaultMessage: 'Less than or equal',
    description: 'Comparison operator of a table filter.',
  },
  greaterThan: {
    id: 'common.propertyFilter.greaterThan',
    defaultMessage: 'Greater than',
    description: 'Comparison operator of a table filter.',
  },
  greaterThanOrEqual: {
    id: 'common.propertyFilter.greaterThanOrEqual',
    defaultMessage: 'Greater than or equal',
    description: 'Comparison operator of a table filter.',
  },
  contains: { id: 'common.propertyFilter.contains', defaultMessage: 'Contains', description: 'Comparison operator of a table filter.' },
  doesNotContain: {
    id: 'common.propertyFilter.doesNotContain',
    defaultMessage: 'Does not contain',
    description: 'Comparison operator of a table filter.',
  },
  equals: { id: 'common.propertyFilter.equals', defaultMessage: 'Equals', description: 'Comparison operator of a table filter.' },
  doesNotEqual: {
    id: 'common.propertyFilter.doesNotEqual',
    defaultMessage: 'Does not equal',
    description: 'Comparison operator of a table filter.',
  },
  startsWith: {
    id: 'common.propertyFilter.startsWith',
    defaultMessage: 'Starts with',
    description: 'Comparison operator of a table filter.',
  },
  doesNotStartWith: {
    id: 'common.propertyFilter.doesNotStartWith',
    defaultMessage: 'Does not start with',
    description: 'Comparison operator of a table filter.',
  },
  editFilter: {
    id: 'common.propertyFilter.editFilter',
    defaultMessage: 'Edit filter',
    description: 'Heading of the pop-up that edits one filter of a table filter.',
  },
  property: {
    id: 'common.propertyFilter.property',
    defaultMessage: 'Property',
    description: 'Label of the field that picks the column a filter applies to, in the pop-up that edits it.',
  },
  operator: {
    id: 'common.propertyFilter.operator',
    defaultMessage: 'Operator',
    description: 'Label of the field that picks the comparison (equals, contains, …) of a filter, in the pop-up that edits it.',
  },
  value: {
    id: 'common.propertyFilter.value',
    defaultMessage: 'Value',
    description: 'Label of the field that holds the value a filter compares with, in the pop-up that edits it.',
  },
  cancel: { id: 'common.propertyFilter.cancel', defaultMessage: 'Cancel', description: 'Button that closes the filter editor unchanged.' },
  apply: { id: 'common.propertyFilter.apply', defaultMessage: 'Apply', description: 'Button that saves the filter editor.' },
  allProperties: {
    id: 'common.propertyFilter.allProperties',
    defaultMessage: 'All properties',
    description: 'Shown in place of a column for a filter that searches every column (free text).',
  },
  showMore: {
    id: 'common.propertyFilter.showMore',
    defaultMessage: 'Show more',
    description: 'Link that shows the filters hidden when a table filter has many.',
  },
  showFewer: {
    id: 'common.propertyFilter.showFewer',
    defaultMessage: 'Show fewer',
    description: 'Link that hides some filters again when a table filter has many.',
  },
  clearFilters: {
    id: 'common.propertyFilter.clearFilters',
    defaultMessage: 'Clear filters',
    description: 'Button that removes every filter of a table.',
  },
  operation: {
    id: 'common.propertyFilter.operation',
    defaultMessage: 'Boolean operator',
    description: 'Screen-reader label of the and/or picker between two filters of a table filter.',
  },
  removeFilter: {
    id: 'common.propertyFilter.removeFilter',
    defaultMessage: 'Remove filter',
    description: 'Action in the filter editor that deletes the filter.',
  },
  removeFilterFromGroup: {
    id: 'common.propertyFilter.removeFilterFromGroup',
    defaultMessage: 'Remove filter from group',
    description: 'Action in the filter editor that takes a filter out of a group of filters joined by and/or.',
  },
  addNewFilter: {
    id: 'common.propertyFilter.addNewFilter',
    defaultMessage: 'Add new filter',
    description: 'Action in the filter editor that adds a filter to the group being edited.',
  },
  addFilterActions: {
    id: 'common.propertyFilter.addFilterActions',
    defaultMessage: 'Add filter actions',
    description: 'Screen-reader label of the menu of ways to add a filter to the group being edited.',
  },
  removeToken: {
    id: 'common.propertyFilter.removeToken',
    defaultMessage: 'Remove filter, {token}',
    description:
      'Screen-reader label of the button that deletes one filter. {token} reads the filter, for example "Status equals COMPLETE".',
  },
  tokenActions: {
    id: 'common.propertyFilter.tokenActions',
    defaultMessage: 'Filter actions, {token}',
    description: 'Screen-reader label of the menu of actions on one filter in the editor. {token} reads the filter.',
  },
  addTokenToGroup: {
    id: 'common.propertyFilter.addTokenToGroup',
    defaultMessage: 'Add filter {token} to group',
    description: 'Action in the filter editor that moves another filter into the group being edited. {token} reads that filter.',
  },
  editGroup: {
    id: 'common.propertyFilter.editGroup',
    defaultMessage: 'Edit filter group {tokens}',
    description: 'Screen-reader label of the button that edits a group of filters. {tokens} lists them, joined by "and" or "or".',
  },
  useText: {
    id: 'common.propertyFilter.useText',
    defaultMessage: 'Use: "{text}"',
    description: 'Suggestion that turns the typed text into a filter on every column. {text} is what was typed.',
  },
  formatToken: {
    id: 'common.propertyFilter.formatToken',
    defaultMessage:
      '{operator, select, equals {{property} equals {value}} not_equals {{property} does not equal {value}} greater_than {{property} is greater than {value}} greater_than_equal {{property} is greater than or equal to {value}} less_than {{property} is less than {value}} less_than_equal {{property} is less than or equal to {value}} contains {{property} contains {value}} not_contains {{property} does not contain {value}} starts_with {{property} starts with {value}} not_starts_with {{property} does not start with {value}} other {{property} {value}}}',
    description:
      'One filter read out for screen readers. {property} is the column (or "All properties"), {value} the value; {operator} picks the comparison and is never shown.',
  },
  valuesOf: {
    id: 'common.propertyFilter.valuesOf',
    defaultMessage: '{property} values',
    description: 'Heading over the values a table filter suggests for one column. {property} is the column name.',
  },
  date: {
    id: 'common.propertyFilter.date',
    defaultMessage: 'Date',
    description: 'Screen-reader label of the date field in the filter editor of a date column.',
  },
  datePlaceholder: {
    id: 'common.propertyFilter.datePlaceholder',
    defaultMessage: 'YYYY/MM/DD',
    description:
      "Placeholder of a filter's date field: year, month and day, in that order, with slashes. The field reads this order in every language.",
  },
  nextMonth: {
    id: 'common.propertyFilter.nextMonth',
    defaultMessage: 'Next month',
    description: 'Screen-reader label of the calendar button that shows the next month, in the filter editor of a date column.',
  },
  previousMonth: {
    id: 'common.propertyFilter.previousMonth',
    defaultMessage: 'Previous month',
    description: 'Screen-reader label of the calendar button that shows the previous month, in the filter editor of a date column.',
  },
  today: {
    id: 'common.propertyFilter.today',
    defaultMessage: 'Today',
    description: "Screen-reader label of today's date in the calendar of the filter editor of a date column.",
  },
});

/** The `formatToken` select keys, one per Cloudscape comparison operator. */
const OPERATOR_KEYS: Record<string, string> = {
  '=': 'equals',
  '!=': 'not_equals',
  '>': 'greater_than',
  '>=': 'greater_than_equal',
  '<': 'less_than',
  '<=': 'less_than_equal',
  ':': 'contains',
  '!:': 'not_contains',
  '^': 'starts_with',
  '!^': 'not_starts_with',
};

/** PropertyFilter's `i18nStrings` in the UI's language: one object per locale, safe in a dependency list. */
export const usePropertyFilterI18nStrings = (): PropertyFilterProps.I18nStrings => {
  const intl = useIntl();
  return useMemo(() => {
    const formatToken = (token: PropertyFilterProps.FormattedToken): string =>
      intl.formatMessage(messages.formatToken, {
        operator: OPERATOR_KEYS[token.operator] ?? 'other',
        property: token.propertyLabel,
        value: token.value,
      });
    return {
      dismissAriaLabel: intl.formatMessage(messages.dismiss),
      clearAriaLabel: intl.formatMessage(messages.clear),
      groupValuesText: intl.formatMessage(messages.values),
      groupPropertiesText: intl.formatMessage(messages.properties),
      operatorsText: intl.formatMessage(messages.operators),
      operationAndText: intl.formatMessage(messages.and),
      operationOrText: intl.formatMessage(messages.or),
      operatorLessText: intl.formatMessage(messages.lessThan),
      operatorLessOrEqualText: intl.formatMessage(messages.lessThanOrEqual),
      operatorGreaterText: intl.formatMessage(messages.greaterThan),
      operatorGreaterOrEqualText: intl.formatMessage(messages.greaterThanOrEqual),
      operatorContainsText: intl.formatMessage(messages.contains),
      operatorDoesNotContainText: intl.formatMessage(messages.doesNotContain),
      operatorEqualsText: intl.formatMessage(messages.equals),
      operatorDoesNotEqualText: intl.formatMessage(messages.doesNotEqual),
      operatorStartsWithText: intl.formatMessage(messages.startsWith),
      operatorDoesNotStartWithText: intl.formatMessage(messages.doesNotStartWith),
      editTokenHeader: intl.formatMessage(messages.editFilter),
      propertyText: intl.formatMessage(messages.property),
      operatorText: intl.formatMessage(messages.operator),
      valueText: intl.formatMessage(messages.value),
      cancelActionText: intl.formatMessage(messages.cancel),
      applyActionText: intl.formatMessage(messages.apply),
      allPropertiesLabel: intl.formatMessage(messages.allProperties),
      tokenLimitShowMore: intl.formatMessage(messages.showMore),
      tokenLimitShowFewer: intl.formatMessage(messages.showFewer),
      clearFiltersText: intl.formatMessage(messages.clearFilters),
      tokenOperatorAriaLabel: intl.formatMessage(messages.operation),
      formatToken,
      removeTokenButtonAriaLabel: (token) => intl.formatMessage(messages.removeToken, { token: formatToken(token) }),
      enteredTextLabel: (text) => intl.formatMessage(messages.useText, { text }),
      groupEditAriaLabel: (group) =>
        intl.formatMessage(messages.editGroup, {
          tokens: intl.formatList(group.tokens.map(formatToken), { type: group.operation === 'or' ? 'disjunction' : 'conjunction' }),
        }),
      tokenEditorTokenActionsAriaLabel: (token) => intl.formatMessage(messages.tokenActions, { token: formatToken(token) }),
      tokenEditorTokenRemoveAriaLabel: (token) => intl.formatMessage(messages.removeToken, { token: formatToken(token) }),
      tokenEditorTokenRemoveLabel: intl.formatMessage(messages.removeFilter),
      tokenEditorTokenRemoveFromGroupLabel: intl.formatMessage(messages.removeFilterFromGroup),
      tokenEditorAddNewTokenLabel: intl.formatMessage(messages.addNewFilter),
      tokenEditorAddTokenActionsAriaLabel: intl.formatMessage(messages.addFilterActions),
      tokenEditorAddExistingTokenAriaLabel: (token) => intl.formatMessage(messages.addTokenToGroup, { token: formatToken(token) }),
      tokenEditorAddExistingTokenLabel: (token) => intl.formatMessage(messages.addTokenToGroup, { token: formatToken(token) }),
    };
  }, [intl]);
};

/** The heading over one column's suggested values ("Status values"), in the UI's language. */
export const usePropertyFilterValuesLabel = (): ((property: string) => string) => {
  const intl = useIntl();
  return useMemo(() => (property: string) => intl.formatMessage(messages.valuesOf, { property }), [intl]);
};

/**
 * The value form of a date property: a date field and a calendar, as Cloudscape's date filtering
 * pattern has. The value is `YYYY-MM-DD`, or null while the field is empty.
 */
export const PropertyFilterDateForm = ({ value, onChange }: PropertyFilterProps.ExtendedOperatorFormProps<string>): React.JSX.Element => {
  const intl = useIntl();
  return (
    <SpaceBetween size="s">
      <DateInput
        value={value ?? ''}
        onChange={({ detail }) => onChange(detail.value || null)}
        placeholder={intl.formatMessage(messages.datePlaceholder)}
        ariaLabel={intl.formatMessage(messages.date)}
      />
      <Calendar
        value={value ?? ''}
        onChange={({ detail }) => onChange(detail.value)}
        i18nStrings={{
          nextMonthAriaLabel: intl.formatMessage(messages.nextMonth),
          previousMonthAriaLabel: intl.formatMessage(messages.previousMonth),
          todayAriaLabel: intl.formatMessage(messages.today),
        }}
      />
    </SpaceBetween>
  );
};
