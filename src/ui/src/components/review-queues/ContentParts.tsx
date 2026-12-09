// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A case item's content parts, beside its questionnaire, in the order the item gives
// them (review_queues/README.md, "Content parts"): why it is in review, as the yellow
// notice this UI gives a reason; facts, line items, checks, earlier results and totals
// as tables; quotes; drafts, which the item's holder edits when the part allows it; and
// documents, which open their pages in the document viewer. What a part holds is shown
// as plain text, and a part with nothing this page can show shows nothing.
import React, { useState } from 'react';
import { defineMessages, useIntl, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { Alert, Box, Container, ExpandableSection, Header, SpaceBetween, Table, Textarea } from '@cloudscape-design/components';

import FileViewer from '../document-viewer/FileViewer';
import { yesNoMessages } from '../questionnaire/answer-messages';
import { parseJsonValue, type Drafts } from '../questionnaire/questionnaire';

/** One part: its type and its data (review_queues/parts.py). */
export interface ContentPart {
  type: string;
  data: unknown;
}

type Row = Record<string, unknown>;

const isRecord = (v: unknown): v is Row => typeof v === 'object' && v !== null && !Array.isArray(v);
/** A value as text: a string as it is, a number in its digits, anything else as nothing. */
const text = (v: unknown): string => (typeof v === 'string' ? v : typeof v === 'number' ? String(v) : '');

/** An item's parts as the API sends them (AWSJSON); anything that is not a part is left out. */
export const parseContentParts = (raw: unknown): ContentPart[] => {
  const value = parseJsonValue(raw);
  return Array.isArray(value) ? value.filter(isRecord).map((p) => ({ type: text(p.type), data: p.data })) : [];
};

const messages = defineMessages<{
  facts: NoMessageValues;
  lineItems: NoMessageValues;
  checks: NoMessageValues;
  priorResults: NoMessageValues;
  totals: NoMessageValues;
  citation: NoMessageValues;
  draft: NoMessageValues;
  document: NoMessageValues;
  name: NoMessageValues;
  value: NoMessageValues;
  item: NoMessageValues;
  amount: NoMessageValues;
  status: NoMessageValues;
  note: NoMessageValues;
  check: NoMessageValues;
  passed: NoMessageValues;
  reason: NoMessageValues;
  outcome: NoMessageValues;
  used: NoMessageValues;
  limit: NoMessageValues;
  section: { readonly section: string };
  page: { readonly page: string };
  draftHint: NoMessageValues;
}>({
  facts: {
    id: 'reviewQueues.contentParts.facts',
    defaultMessage: 'Facts',
    description: "Heading of a table of labelled values shown beside a case item's questions, when the workflow gave it no heading.",
  },
  lineItems: {
    id: 'reviewQueues.contentParts.lineItems',
    defaultMessage: 'Line items',
    description:
      "Heading of a table of line items (such as the lines of a bill) shown beside a case item's questions, when the workflow gave it no heading.",
  },
  checks: {
    id: 'reviewQueues.contentParts.checks',
    defaultMessage: 'Checks',
    description:
      "Heading of a table of rule checks, passed or not, shown beside a case item's questions, when the workflow gave it no heading.",
  },
  priorResults: {
    id: 'reviewQueues.contentParts.priorResults',
    defaultMessage: 'Earlier results',
    description: "Heading of a table of earlier review results shown beside a case item's questions, when the workflow gave it no heading.",
  },
  totals: {
    id: 'reviewQueues.contentParts.totals',
    defaultMessage: 'Totals',
    description:
      "Heading of a table of amounts used and their limits shown beside a case item's questions, when the workflow gave it no heading.",
  },
  citation: {
    id: 'reviewQueues.contentParts.citation',
    defaultMessage: 'Quote',
    description: "Heading of a quote from a source document shown beside a case item's questions, when the workflow gave it no heading.",
  },
  draft: {
    id: 'reviewQueues.contentParts.draft',
    defaultMessage: 'Draft',
    description: "Heading of a drafted text (such as a letter) shown beside a case item's questions, when the workflow gave it no label.",
  },
  document: {
    id: 'reviewQueues.contentParts.document',
    defaultMessage: 'Document',
    description: "Heading of a document whose pages open beside a case item's questions, when the workflow gave it no label.",
  },
  name: {
    id: 'reviewQueues.contentParts.name',
    defaultMessage: 'Name',
    description: 'Column header, in the tables beside a case item’s questions, of what a value or a total is.',
  },
  value: {
    id: 'reviewQueues.contentParts.value',
    defaultMessage: 'Value',
    description: 'Column header of the values in a table of facts.',
  },
  item: {
    id: 'reviewQueues.contentParts.item',
    defaultMessage: 'Item',
    description:
      'Column header of what a line is, in a table of line items, or what an earlier result was about, in a table of earlier results.',
  },
  amount: {
    id: 'reviewQueues.contentParts.amount',
    defaultMessage: 'Amount',
    description: 'Column header of the amounts in a table of line items.',
  },
  status: {
    id: 'reviewQueues.contentParts.status',
    defaultMessage: 'Status',
    description: 'Column header of the statuses in a table of line items.',
  },
  note: {
    id: 'reviewQueues.contentParts.note',
    defaultMessage: 'Note',
    description: 'Column header of the notes in a table of line items or of earlier results.',
  },
  check: {
    id: 'reviewQueues.contentParts.check',
    defaultMessage: 'Check',
    description: 'Column header of what was checked, in a table of rule checks.',
  },
  passed: {
    id: 'reviewQueues.contentParts.passed',
    defaultMessage: 'Passed',
    description: 'Column header, in a table of rule checks, of whether a check passed: Yes or No.',
  },
  reason: {
    id: 'reviewQueues.contentParts.reason',
    defaultMessage: 'Reason',
    description: 'Column header of why a check passed or not, in a table of rule checks.',
  },
  outcome: {
    id: 'reviewQueues.contentParts.outcome',
    defaultMessage: 'Outcome',
    description: 'Column header of how an earlier review ended, in a table of earlier results.',
  },
  used: {
    id: 'reviewQueues.contentParts.used',
    defaultMessage: 'Used',
    description: 'Column header of the amount used so far, in a table of totals.',
  },
  limit: {
    id: 'reviewQueues.contentParts.limit',
    defaultMessage: 'Limit',
    description: 'Column header of the most that can be used, in a table of totals.',
  },
  section: {
    id: 'reviewQueues.contentParts.section',
    defaultMessage: 'Section {section}',
    description: 'Where a quote beside a case item’s questions is from: the section of its document. {section} is its number or name.',
  },
  page: {
    id: 'reviewQueues.contentParts.page',
    defaultMessage: 'Page {page}',
    description: 'Where a quote beside a case item’s questions is from: the page of its document. {page} is the page number.',
  },
  draftHint: {
    id: 'reviewQueues.contentParts.draftHint',
    defaultMessage: 'You can edit this text. Your version goes to the workflow with your answers.',
    description: 'Under the heading of a drafted text (such as a letter) that the person working a case item may edit before submitting.',
  },
});

/** The parts shown as a table: the heading when the part has none, and the header of each column by its key in a row. */
const TABLES: Record<string, { title: MessageDescriptor; columns: Record<string, MessageDescriptor> }> = {
  facts: { title: messages.facts, columns: { label: messages.name, value: messages.value } },
  line_items: {
    title: messages.lineItems,
    columns: { description: messages.item, amount: messages.amount, status: messages.status, note: messages.note },
  },
  checks: { title: messages.checks, columns: { label: messages.check, passed: messages.passed, reason: messages.reason } },
  prior_results: { title: messages.priorResults, columns: { title: messages.item, outcome: messages.outcome, note: messages.note } },
  totals: { title: messages.totals, columns: { label: messages.name, used: messages.used, limit: messages.limit } },
};

const cellText = (value: unknown, intl: IntlShape): string =>
  typeof value === 'boolean' ? intl.formatMessage(value ? yesNoMessages.yes : yesNoMessages.no) : text(value);

/** A part's `items` as a table, with the columns some row fills; a row with `highlight` is bold. */
const PartTable = ({ data, spec }: { data: Row; spec: (typeof TABLES)[string] }): React.JSX.Element | null => {
  const intl = useIntl();
  const rows = Array.isArray(data.items) ? data.items.filter(isRecord) : [];
  const columns = Object.entries(spec.columns).filter(([key]) => rows.some((row) => cellText(row[key], intl)));
  if (columns.length === 0) return null;
  return (
    <Table
      variant="container"
      wrapLines
      header={<Header variant="h2">{text(data.title) || intl.formatMessage(spec.title)}</Header>}
      items={rows}
      columnDefinitions={columns.map(([key, header], index) => ({
        id: key,
        header: intl.formatMessage(header),
        isRowHeader: index === 0,
        cell: (row: Row) => (row.highlight === true ? <Box fontWeight="bold">{cellText(row[key], intl)}</Box> : cellText(row[key], intl)),
      }))}
    />
  );
};

/** A document's pages, read only once it is opened; `open` says whether it starts opened. */
const DocumentPart = ({ objectKey, label, open }: { objectKey: string; label: string; open: boolean }): React.JSX.Element => {
  const [expanded, setExpanded] = useState(open);
  return (
    <ExpandableSection variant="container" headerText={label} expanded={expanded} onChange={({ detail }) => setExpanded(detail.expanded)}>
      {expanded && <FileViewer objectKey={objectKey} />}
    </ExpandableSection>
  );
};

/** Plain text, its line breaks kept. */
const Text = ({ children }: { children: string }): React.JSX.Element => (
  <Box variant="p">
    <span style={{ whiteSpace: 'pre-wrap' }}>{children}</span>
  </Box>
);

interface ContentPartsProps {
  parts: ContentPart[];
  /** The edited text of the editable drafts, by name: once the item is submitted, the edits its result recorded. */
  drafts: Drafts;
  /** Given while the holder may answer: an editable draft's text changed. */
  onDraft?: (name: string, text: string) => void;
  /** An action is running: the drafts can't change meanwhile. */
  disabled?: boolean;
}

const Part = ({ part, first, drafts, onDraft, disabled }: Omit<ContentPartsProps, 'parts'> & { part: ContentPart; first: boolean }) => {
  const intl = useIntl();
  const data = isRecord(part.data) ? part.data : {};
  const table = TABLES[part.type];
  if (table) return <PartTable data={data} spec={table} />;
  switch (part.type) {
    case 'reason': {
      const reason = text(part.data) || text(data.text);
      return reason ? <Alert type="warning">{reason}</Alert> : null;
    }
    case 'citation': {
      const quote = text(data.text);
      if (!quote) return null;
      const where = [
        text(data.source),
        text(data.section) && intl.formatMessage(messages.section, { section: text(data.section) }),
        text(data.page) && intl.formatMessage(messages.page, { page: text(data.page) }),
      ]
        .filter(Boolean)
        .join(', ');
      return (
        <Container header={<Header description={where || undefined}>{text(data.title) || intl.formatMessage(messages.citation)}</Header>}>
          <Text>{quote}</Text>
        </Container>
      );
    }
    case 'draft': {
      const name = text(data.name);
      const label = text(data.label) || intl.formatMessage(messages.draft);
      const value = drafts[name] ?? text(data.text);
      const editable = data.editable === true && !!name && !!onDraft;
      return (
        <Container header={<Header description={editable ? intl.formatMessage(messages.draftHint) : undefined}>{label}</Header>}>
          {editable ? (
            <Textarea
              value={value}
              rows={10}
              ariaLabel={label}
              disabled={disabled}
              onChange={({ detail }) => onDraft?.(name, detail.value)}
            />
          ) : (
            <Text>{value}</Text>
          )}
        </Container>
      );
    }
    case 'document': {
      const objectKey = text(data.key);
      return objectKey ? (
        <DocumentPart objectKey={objectKey} label={text(data.label) || intl.formatMessage(messages.document)} open={first} />
      ) : null;
    }
    default:
      return null;
  }
};

/** The parts in their order; the first document is open, and the others open when chosen. */
const ContentParts = ({ parts, ...rest }: ContentPartsProps): React.JSX.Element => {
  const seen = new Map<string, number>();
  return (
    <SpaceBetween size="l">
      {parts.map((part) => {
        // A key unique in the list that stays with the part: its type, and how many of that type came before.
        const n = (seen.get(part.type) ?? 0) + 1;
        seen.set(part.type, n);
        return <Part key={`${part.type}:${n}`} part={part} first={n === 1} {...rest} />;
      })}
    </SpaceBetween>
  );
};

export default ContentParts;
