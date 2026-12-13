// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// History › Field Edits: saved changes to a document's fields, one row per field, newest
// first.
//
// The document's History report passes its rows, read from the document history's
// `field_edited` entries across all sections (with a Section column). The Test Studio
// label editor, which has no document history, passes the open section instead: its
// rows come from the section's `_editHistory`, which the review API writes for a label
// (as `baselineEdits`: the label is ground truth). An entry that changed no field (a
// label confirmed as correct) is not a field edit. A save that changed a top-level key
// of the section result outside its extracted values (`otherChangedKeys`, such as
// `document_class`) lists that key as the field, with no values.
import React from 'react';
import { Box, Table } from '@cloudscape-design/components';
import type { TableProps } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import { useFormatters } from '../../i18n/format';
import { formatDateTime } from '../../utils/date-time';

const messages = defineMessages<{
  columnWhen: NoMessageValues;
  columnBy: NoMessageValues;
  columnSection: NoMessageValues;
  columnField: NoMessageValues;
  columnFrom: NoMessageValues;
  columnTo: NoMessageValues;
  columnAppliesTo: NoMessageValues;
  appliesToPrediction: NoMessageValues;
  appliesToBaseline: NoMessageValues;
  unknownEditor: NoMessageValues;
  emptyValue: NoMessageValues;
  emptyNoEdits: NoMessageValues;
  emptyNoSection: NoMessageValues;
}>({
  columnWhen: {
    id: 'editScreen.fieldEdits.column.when',
    defaultMessage: 'When',
    description: 'Column header of History › Field Edits on the edit page: when the edit was saved.',
  },
  columnBy: {
    id: 'editScreen.fieldEdits.column.by',
    defaultMessage: 'By',
    description: 'Column header of History › Field Edits on the edit page: who saved the edit.',
  },
  columnSection: {
    id: 'editScreen.fieldEdits.column.section',
    defaultMessage: 'Section',
    description: "Column header of History › Field Edits in a document's History report: the id of the section whose field was changed.",
  },
  columnField: {
    id: 'editScreen.fieldEdits.column.field',
    defaultMessage: 'Field',
    description: 'Column header of History › Field Edits on the edit page: the path of the field that was changed.',
  },
  columnFrom: {
    id: 'editScreen.fieldEdits.column.from',
    defaultMessage: 'From',
    description: "Column header of History › Field Edits on the edit page: the field's value before the edit.",
  },
  columnTo: {
    id: 'editScreen.fieldEdits.column.to',
    defaultMessage: 'To',
    description: "Column header of History › Field Edits on the edit page: the field's value after the edit.",
  },
  columnAppliesTo: {
    id: 'editScreen.fieldEdits.column.appliesTo',
    defaultMessage: 'Applies to',
    description:
      'Column header of History › Field Edits on the edit page, shown when an edit changed the evaluation baseline: which values the edit changed.',
  },
  appliesToPrediction: {
    id: 'editScreen.fieldEdits.appliesTo.prediction',
    defaultMessage: 'Prediction',
    description: "Applies to cell of History › Field Edits on the edit page: the edit changed the section's extracted values.",
  },
  appliesToBaseline: {
    id: 'editScreen.fieldEdits.appliesTo.baseline',
    defaultMessage: 'Baseline',
    description: "Applies to cell of History › Field Edits on the edit page: the edit changed the section's evaluation baseline.",
  },
  unknownEditor: {
    id: 'editScreen.fieldEdits.unknownEditor',
    defaultMessage: 'Unknown',
    description: 'By cell of History › Field Edits on the edit page when the saved edit names nobody.',
  },
  emptyValue: {
    id: 'editScreen.fieldEdits.emptyValue',
    defaultMessage: '(empty)',
    description: 'From or To cell of History › Field Edits on the edit page when the field had no value.',
  },
  emptyNoEdits: {
    id: 'editScreen.fieldEdits.empty.noEdits',
    defaultMessage: 'No field has been edited in this section yet.',
    description: 'Shown in History › Field Edits on the edit page when no field of the open section has been edited.',
  },
  emptyNoSection: {
    id: 'editScreen.fieldEdits.empty.noSection',
    defaultMessage: 'Open a section to see its field edits.',
    description: 'Shown in History › Field Edits on the edit page while no section is open.',
  },
});

interface EditSide {
  changedFields?: string[];
  changeCount?: number;
  diffs?: Record<string, { originalValue?: unknown; newValue?: unknown }>;
  /** Top-level keys of the section result, outside `inference_result`, that the save changed. */
  otherChangedKeys?: string[];
}

interface EditEntry {
  timestamp?: string;
  editedBy?: string;
  editedByEmail?: string;
  predictionEdits?: EditSide;
  baselineEdits?: EditSide;
}

export interface FieldEditRow {
  id: string;
  at: string;
  /** Who saved the edit: their e-mail address or user id, as the entry records it; null when it names nobody. */
  by: string | null;
  /** The section the field belongs to; set by the document's History report, which lists every section. */
  section?: string;
  field: string;
  from: unknown;
  to: unknown;
  /** Which values the edit changed: the extracted prediction or the evaluation baseline. */
  appliesTo: typeof APPLIES_TO_PREDICTION | typeof APPLIES_TO_BASELINE;
  /** False for an entry that recorded which fields changed but not their values. */
  hasValues: boolean;
}

/** The values of a row's `appliesTo`: an edit of the extracted prediction, or of the evaluation baseline. */
export const APPLIES_TO_PREDICTION = 'Prediction' as const;
const APPLIES_TO_BASELINE = 'Baseline' as const;

/** How the Applies to column words a row's `appliesTo`. */
const appliesToMessages: Record<FieldEditRow['appliesTo'], TypedMessageDescriptor<NoMessageValues>> = {
  Prediction: messages.appliesToPrediction,
  Baseline: messages.appliesToBaseline,
};

const historyOf = (data: Record<string, unknown> | null | undefined): EditEntry[] =>
  Array.isArray(data?._editHistory) ? (data._editHistory as EditEntry[]) : [];

const rowsOf = (entry: EditEntry, index: string, side: EditSide | undefined, appliesTo: FieldEditRow['appliesTo']): FieldEditRow[] => {
  if (!side) return [];
  const base = { at: entry.timestamp ?? '', by: entry.editedByEmail || entry.editedBy || null, appliesTo };
  const diffs = side.diffs ?? {};
  const fields = Object.keys(diffs).length > 0 ? Object.keys(diffs) : (side.changedFields ?? []);
  const fieldRows = fields.map((field) => ({
    ...base,
    id: `${index}-${appliesTo}-${field}`,
    field,
    from: diffs[field]?.originalValue,
    to: diffs[field]?.newValue,
    hasValues: field in diffs,
  }));
  return [...fieldRows, ...otherKeyRows(side.otherChangedKeys, base, `${index}-${appliesTo}`)];
};

/** One row, with no values, per top-level key a save changed outside the extracted values. */
export const otherKeyRows = (
  keys: unknown,
  base: Pick<FieldEditRow, 'at' | 'by' | 'appliesTo' | 'section'>,
  idPrefix: string,
): FieldEditRow[] =>
  (Array.isArray(keys) ? keys.filter((k): k is string => typeof k === 'string' && k !== '') : []).map((key) => ({
    ...base,
    id: `${idPrefix}-key-${key}`,
    field: key,
    from: undefined,
    to: undefined,
    hasValues: false,
  }));

/**
 * The field edit rows of a section, newest first, from its prediction's and its
 * baseline's `_editHistory`. A direct edit writes the same entry to both files, so an
 * entry already read from the prediction is not read again from the baseline.
 */
export const fieldEditRows = (
  sectionData: Record<string, unknown> | null | undefined,
  baselineData?: Record<string, unknown> | null,
): FieldEditRow[] => {
  const seen = new Set<string>();
  const rows: FieldEditRow[] = [];
  const read = (entries: EditEntry[], file: string) =>
    entries.forEach((entry, i) => {
      const key = `${entry.timestamp ?? ''}|${entry.editedBy ?? ''}`;
      if (seen.has(key)) return;
      seen.add(key);
      rows.push(...rowsOf(entry, `${file}${i}`, entry.predictionEdits, APPLIES_TO_PREDICTION));
      rows.push(...rowsOf(entry, `${file}${i}`, entry.baselineEdits, APPLIES_TO_BASELINE));
    });
  read(historyOf(sectionData), 'p');
  read(historyOf(baselineData), 'b');
  return rows.sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime());
};

const formatValue = (value: unknown, intl: IntlShape): string => {
  if (value === undefined || value === null || value === '') return intl.formatMessage(messages.emptyValue);
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
};

/** The Table states and paging a caller that loads the rows itself passes through. */
export type FieldEditsTableState = Pick<TableProps<FieldEditRow>, 'loading' | 'loadingText' | 'empty' | 'pagination' | 'footer'>;

type FieldEditsTableProps =
  | {
      /** The open section's result; null while no section is open. */
      sectionData: Record<string, unknown> | null;
      baselineData?: Record<string, unknown> | null;
    }
  | {
      /** The rows to list (the document's History report), newest first. */
      rows: readonly FieldEditRow[];
      tableState?: FieldEditsTableState;
    };

const FieldEditsTable = (props: FieldEditsTableProps): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  const rows = 'rows' in props ? props.rows : fieldEditRows(props.sectionData, props.baselineData);
  const showAppliesTo = rows.some((r) => r.appliesTo === 'Baseline');
  // The document's History lists every section: Time, Section, Field, From, To, By. The open section's: Time, By, Field, From, To.
  const acrossSections = 'rows' in props;
  const byColumn: TableProps.ColumnDefinition<FieldEditRow> = {
    id: 'by',
    header: intl.formatMessage(messages.columnBy),
    cell: (r) => r.by ?? intl.formatMessage(messages.unknownEditor),
  };
  const columns: TableProps.ColumnDefinition<FieldEditRow>[] = [
    { id: 'at', header: intl.formatMessage(messages.columnWhen), cell: (r) => (r.at ? formatDateTime(r.at, locale) : '-') },
    acrossSections ? { id: 'section', header: intl.formatMessage(messages.columnSection), cell: (r) => r.section ?? '-' } : byColumn,
    { id: 'field', header: intl.formatMessage(messages.columnField), cell: (r) => <code>{r.field}</code> },
    {
      id: 'from',
      header: intl.formatMessage(messages.columnFrom),
      cell: (r) => (r.hasValues ? <Box color="text-body-secondary">{formatValue(r.from, intl)}</Box> : '-'),
    },
    { id: 'to', header: intl.formatMessage(messages.columnTo), cell: (r) => (r.hasValues ? formatValue(r.to, intl) : '-') },
    ...(acrossSections ? [byColumn] : []),
    ...(showAppliesTo
      ? [
          {
            id: 'appliesTo',
            header: intl.formatMessage(messages.columnAppliesTo),
            cell: (r: FieldEditRow) => intl.formatMessage(appliesToMessages[r.appliesTo]),
          },
        ]
      : []),
  ];
  if ('rows' in props) {
    return <Table variant="embedded" items={[...props.rows]} trackBy="id" columnDefinitions={columns} {...props.tableState} />;
  }
  return (
    <Table
      variant="embedded"
      items={rows}
      trackBy="id"
      columnDefinitions={columns}
      empty={
        <Box color="text-body-secondary">
          {props.sectionData ? <FormattedMessage {...messages.emptyNoEdits} /> : <FormattedMessage {...messages.emptyNoSection} />}
        </Box>
      }
    />
  );
};

export default FieldEditsTable;
