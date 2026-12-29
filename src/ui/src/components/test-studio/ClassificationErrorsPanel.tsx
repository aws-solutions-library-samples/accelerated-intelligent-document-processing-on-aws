// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Which documents a test run misclassified, and as what.
 *
 * The run view used to report classification as two aggregate percentages, so a
 * misclassified document could only be found by opening the markdown evaluation
 * report. That matters more than a percentage suggests: extraction runs against
 * the class's schema, so a wrong class makes every field beneath it meaningless,
 * and it can be *confidently* wrong — which means the document also ranks
 * low-priority by confidence alert count in the annotation queue and never gets
 * opened. This panel is the route in.
 */

import React from 'react';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { Alert, Badge, Box, Container, Header, Link, Table } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';

import type { ClassificationError, ClassificationErrors, PredictedSectionSummary } from '../../graphql/awsjson-types';
import { compareByShownText } from '../../i18n/collate';
import { testSetAnnotateHref } from '../../routes/constants';
import { formatPageRanges } from '../common/classification-comparison-utils';
import { headerWidth, textColumnWidth } from './headerWidths';

interface ClassificationErrorsPanelProps {
  classificationErrors: ClassificationErrors | null;
  /** Owning test set, needed to link a row to its document. Omitted for runs whose set is unknown. */
  testSetId?: string | null;
}

const messages = defineMessages<{
  kindClass: NoMessageValues;
  kindUnmatched: NoMessageValues;
  kindOrder: NoMessageValues;
  unknown: NoMessageValues;
  notRecorded: NoMessageValues;
  noPredictedSection: NoMessageValues;
  firstSections: { readonly shown: number; readonly count: number };
  somePagesNotRecorded: NoMessageValues;
  title: NoMessageValues;
  description: NoMessageValues;
  truncated: { readonly shown: number; readonly total: number };
  columnIssue: NoMessageValues;
  columnDocument: NoMessageValues;
  columnExpected: NoMessageValues;
  columnPredicted: NoMessageValues;
  columnPages: NoMessageValues;
  noMatchingSection: NoMessageValues;
  empty: NoMessageValues;
  footer: { readonly count: number };
  footerAtLeast: { readonly count: number };
}>({
  kindClass: {
    id: 'testStudio.classificationErrors.kind.class',
    defaultMessage: 'Wrong class',
    description:
      'Badge in the Issue column of the Classification errors panel of a test run: the prediction gave a ground-truth section the wrong document class.',
  },
  kindUnmatched: {
    id: 'testStudio.classificationErrors.kind.unmatched',
    defaultMessage: 'No matching section',
    description:
      'Badge in the Issue column of the Classification errors panel of a test run: the evaluation paired no predicted section with a ground-truth section.',
  },
  kindOrder: {
    id: 'testStudio.classificationErrors.kind.order',
    defaultMessage: 'Page order',
    description:
      'Badge in the Issue column of the Classification errors panel of a test run: the prediction put the pages in another order.',
  },
  unknown: {
    id: 'testStudio.classificationErrors.unknown',
    defaultMessage: 'Unknown',
    description:
      'Shown in the Classification errors panel of a test run in place of an issue kind or a predicted document class the result does not name.',
  },
  notRecorded: {
    id: 'testStudio.classificationErrors.notRecorded',
    defaultMessage: 'not recorded',
    description:
      'Predicted class cell of the Classification errors panel when the evaluation kept no record of what the prediction put on the section’s pages. Lowercase, in italics.',
  },
  noPredictedSection: {
    id: 'testStudio.classificationErrors.noPredictedSection',
    defaultMessage: 'no predicted section on these pages',
    description:
      'Predicted class cell of the Classification errors panel when no predicted section covers the ground-truth section’s pages. Lowercase, in italics.',
  },
  firstSections: {
    id: 'testStudio.classificationErrors.firstSections',
    defaultMessage: 'first {shown, number} of {count, number} predicted sections',
    description:
      'Small note under the predicted classes of a row of the Classification errors panel when the row lists only some of the predicted sections. {shown} is how many it lists; {count} how many there are (always more than one).',
  },
  somePagesNotRecorded: {
    id: 'testStudio.classificationErrors.somePagesNotRecorded',
    defaultMessage: 'some pages not recorded',
    description:
      'Small note under the predicted classes of a row of the Classification errors panel when the evaluation kept no record of the prediction for some of the pages.',
  },
  title: {
    id: 'testStudio.classificationErrors.title',
    defaultMessage: 'Classification errors',
    description:
      'Heading of the panel on a test run’s results page that lists the ground-truth sections the prediction classified wrongly.',
  },
  description: {
    id: 'testStudio.classificationErrors.description',
    defaultMessage:
      "Ground-truth sections the prediction got wrong. A wrong class means extraction ran the wrong schema, so that section's fields are unreliable even where they look plausible. No matching section means the evaluation paired no predicted section with those pages: the prediction split them differently or, where the row says not recorded, the evaluation has no record of what the prediction put there.",
    description:
      'Description under the heading of the Classification errors panel of a test run. "Wrong class", "No matching section" and "not recorded" are the texts the table shows; use the same translations.',
  },
  truncated: {
    id: 'testStudio.classificationErrors.truncated',
    defaultMessage:
      "Showing the first {shown, number} of {total, number} — wrong-class errors first. The full detail is in each document's evaluation report.",
    description:
      'Notice in the Classification errors panel of a test run when the run reported more errors than the panel lists. {shown} is how many it lists; {total} how many the run reported.',
  },
  columnIssue: {
    id: 'testStudio.classificationErrors.column.issue',
    defaultMessage: 'Issue',
    description:
      'Column header of the Classification errors panel of a test run: the kind of error (wrong class, no matching section, page order).',
  },
  columnDocument: {
    id: 'testStudio.classificationErrors.column.document',
    defaultMessage: 'Document',
    description: 'Column header of the Classification errors panel of a test run: the document the error is in.',
  },
  columnExpected: {
    id: 'testStudio.classificationErrors.column.expected',
    defaultMessage: 'Expected class',
    description: 'Column header of the Classification errors panel of a test run: the document class the ground truth gives the section.',
  },
  columnPredicted: {
    id: 'testStudio.classificationErrors.column.predicted',
    defaultMessage: 'Predicted class',
    description: 'Column header of the Classification errors panel of a test run: the document class the prediction gave the section.',
  },
  columnPages: {
    id: 'testStudio.classificationErrors.column.pages',
    defaultMessage: 'Pages (expected / predicted)',
    description:
      'Column header of the Classification errors panel of a test run: the section’s pages in the ground truth, then in the prediction, separated by a slash.',
  },
  noMatchingSection: {
    id: 'testStudio.classificationErrors.noMatchingSection',
    defaultMessage: 'no matching section',
    description:
      'Predicted class cell of the Classification errors panel when the evaluation paired no predicted section with the ground-truth section. Lowercase, in italics.',
  },
  empty: {
    id: 'testStudio.classificationErrors.empty',
    defaultMessage: 'No classification errors',
    description: 'Shown in the table of the Classification errors panel of a test run when it has no rows.',
  },
  footer: {
    id: 'testStudio.classificationErrors.footer',
    defaultMessage:
      '{count, plural, one {# section} other {# sections}} extracted under the wrong schema. Correct the class in the annotation queue and re-extract, then re-run to see the effect on accuracy.',
    description:
      'Footer of the Classification errors panel of a test run. {count} is the number of ground-truth sections the prediction gave the wrong class.',
  },
  footerAtLeast: {
    id: 'testStudio.classificationErrors.footerAtLeast',
    defaultMessage:
      'At least {count, plural, one {# section} other {# sections}} extracted under the wrong schema. Correct the class in the annotation queue and re-extract, then re-run to see the effect on accuracy.',
    description:
      'Footer of the Classification errors panel of a test run when the panel lists only part of the errors, so the count is a minimum. {count} is the number of listed sections the prediction gave the wrong class.',
  },
});

const KIND_LABEL: Record<string, (typeof messages)['kindClass']> = {
  class: messages.kindClass,
  unmatched: messages.kindUnmatched,
  order: messages.kindOrder,
};

const KIND_COLOUR: Record<string, 'red' | 'severity-medium' | 'grey'> = {
  class: 'red',
  unmatched: 'severity-medium',
  order: 'grey',
};

const formatPages = (pages: number[] | undefined): string =>
  formatPageRanges((pages ?? []).filter((page) => typeof page === 'number').map((page) => page + 1));

const formatRuns = (runs: number[][] | undefined): string =>
  (runs ?? [])
    .filter((run) => Array.isArray(run) && run.length === 2 && run.every((page) => typeof page === 'number'))
    .map(([first, last]) => (first === last ? `${first + 1}` : `${first + 1}-${last + 1}`))
    .join(', ') || '—';

const formatPagesInOrder = (pages: number[] | undefined): string => {
  const runs: [number, number][] = [];
  for (const page of (pages ?? []).filter((value) => typeof value === 'number')) {
    const last = runs[runs.length - 1];
    if (last && page === last[1] + 1) last[1] = page;
    else runs.push([page, page]);
  }
  return formatRuns(runs);
};

/**
 * A run aggregated by an earlier release reports an unmatched section as kind
 * `class`, with the matcher's "No Match" as its predicted class and no predicted
 * pages, and keeps that in its cached result. Such an entry is shown as unmatched.
 */
const readLegacyNoMatch = (error: ClassificationError): ClassificationError =>
  error.kind === 'class' && error.predicted_class === 'No Match' && !error.predicted_pages?.length && !error.predicted_sections
    ? { ...error, kind: 'unmatched', predicted_class: null }
    : error;

const predictedSplit = (intl: IntlShape, sections: PredictedSectionSummary[], count: number, incomplete: boolean): React.JSX.Element => {
  if (count === 0) return <i>{intl.formatMessage(incomplete ? messages.notRecorded : messages.noPredictedSection)}</i>;
  const groups: { name: string; size: number }[] = [];
  for (const section of sections) {
    const name = section.class ?? intl.formatMessage(messages.unknown);
    const last = groups[groups.length - 1];
    if (last && last.name === name) last.size += 1;
    else groups.push({ name, size: 1 });
  }
  return (
    <span>
      {groups.map(({ name, size }) => (size > 1 ? `${name} ×${size}` : name)).join(' | ')}
      {/* The table does not wrap its cells, so the notes under the classes wrap themselves: « les 5 premières des
          11 sections prédites » is wider than the column in French (review round 3, S1). */}
      {count > sections.length && (
        <Box variant="small" color="text-body-secondary" display="block">
          <span style={{ whiteSpace: 'normal' }}>
            <FormattedMessage {...messages.firstSections} values={{ shown: sections.length, count }} />
          </span>
        </Box>
      )}
      {incomplete && (
        <Box variant="small" color="text-body-secondary" display="block">
          <span style={{ whiteSpace: 'normal' }}>
            <FormattedMessage {...messages.somePagesNotRecorded} />
          </span>
        </Box>
      )}
    </span>
  );
};

const predictedPages = (item: ClassificationError): string => {
  if (!item.predicted_sections) return formatPages(item.predicted_pages);
  const pages = item.predicted_sections.map((section) => formatRuns(section.page_ranges));
  if ((item.predicted_section_count ?? 0) > item.predicted_sections.length) pages.push('…');
  return pages.length > 0 ? pages.join(' | ') : '—';
};

const ClassificationErrorsPanel = ({ classificationErrors, testSetId }: ClassificationErrorsPanelProps): React.JSX.Element | null => {
  const intl = useIntl();
  const errors = (classificationErrors?.errors ?? []).map(readLegacyNoMatch);
  const total = classificationErrors?.total ?? errors.length;
  const truncated = Boolean(classificationErrors?.truncated);

  // No default sorting state: the server orders wrong-class errors first, and
  // that is the order to open in. The hook supplies the state the sortable
  // headers need, which they previously rendered without — so the chevrons
  // offered a sort nothing carried out.
  //
  // Called before the empty return below, as hooks must be.
  const { items, collectionProps } = useLocaleCollection(errors, { sorting: {} });

  // Nothing to say when a run classified everything correctly. Rendering an
  // empty table would read as "no data" rather than "no problems".
  if (total === 0) return null;

  // Counted over the CAPPED list, since the backend reports only an overall
  // `total` and no per-kind total (see MAX_CLASSIFICATION_ERRORS). So when the
  // list is truncated this is a floor, and the footer has to say so rather than
  // state it as the count.
  const classErrorCount = errors.filter((e) => e.kind === 'class').length;

  // The Issue column's text, which it also sorts by.
  const kindLabel = (item: ClassificationError): string => {
    const label = KIND_LABEL[item.kind ?? ''];
    return label ? intl.formatMessage(label) : (item.kind ?? intl.formatMessage(messages.unknown));
  };

  // The table does not wrap its lines. In the language shown, Pages is as wide as its header (« Pages (attendues /
  // prédites) », like the English, did not fit its share of the box) and Issue as its badges (« Aucune section
  // correspondante » had 7 px left in its share); the document and the classes, which are data, share the rest of
  // the box, so the table does not scroll sideways (review round 3, S8). Keyed by the two widths, which follow the
  // language shown.
  const issueWidth = textColumnWidth(
    intl.formatMessage(messages.columnIssue),
    Object.values(KIND_LABEL).map((label) => intl.formatMessage(label)),
    120,
  );
  const pagesWidth = headerWidth(intl.formatMessage(messages.columnPages), 120);

  return (
    <Container
      header={
        <Header variant="h3" counter={`(${total})`} description={intl.formatMessage(messages.description)}>
          <FormattedMessage {...messages.title} />
        </Header>
      }
    >
      {classificationErrors?.truncated && (
        <Box padding={{ bottom: 's' }}>
          <Alert type="info">
            <FormattedMessage {...messages.truncated} values={{ shown: errors.length, total }} />
          </Alert>
        </Box>
      )}
      <Table
        key={`${issueWidth}:${pagesWidth}`}
        resizableColumns
        variant="embedded"
        contentDensity="compact"
        items={items}
        sortingColumn={collectionProps.sortingColumn}
        sortingDescending={collectionProps.sortingDescending}
        onSortingChange={collectionProps.onSortingChange}
        columnDefinitions={[
          {
            id: 'kind',
            header: intl.formatMessage(messages.columnIssue),
            width: issueWidth,
            cell: (item: ClassificationError) => <Badge color={KIND_COLOUR[item.kind ?? 'order'] ?? 'grey'}>{kindLabel(item)}</Badge>,
            sortingField: 'kind',
            sortingComparator: compareByShownText(kindLabel, intl.locale, (item) => item.kind ?? ''),
          },
          {
            id: 'document',
            header: intl.formatMessage(messages.columnDocument),
            cell: (item: ClassificationError) =>
              testSetId && item.doc_key ? (
                // Deep link so the row is actionable: correcting the class is
                // done in the annotation queue, not here.
                //
                // The helper supplies BOTH the leading '#' and the ?doc= param.
                // Adding either here produced '##/test-studio/...', where
                // everything after the first '#' is the fragment — so HashRouter
                // saw a path of '#/test-studio/...', matched nothing, dropped the
                // query, and every row landed on the app root.
                <Link href={testSetAnnotateHref(testSetId, item.doc_key, 'test-studio')}>{item.doc_key}</Link>
              ) : (
                (item.doc_key ?? '—')
              ),
            sortingField: 'doc_key',
          },
          {
            id: 'expected',
            header: intl.formatMessage(messages.columnExpected),
            cell: (item: ClassificationError) => item.expected_class ?? '—',
            sortingField: 'expected_class',
          },
          {
            id: 'predicted',
            header: intl.formatMessage(messages.columnPredicted),
            cell: (item: ClassificationError) =>
              item.predicted_sections
                ? predictedSplit(
                    intl,
                    item.predicted_sections,
                    item.predicted_section_count ?? item.predicted_sections.length,
                    Boolean(item.predicted_sections_incomplete),
                  )
                : (item.predicted_class ?? <i>{intl.formatMessage(messages.noMatchingSection)}</i>),
            sortingField: 'predicted_class',
          },
          {
            id: 'pages',
            header: intl.formatMessage(messages.columnPages),
            width: pagesWidth,
            minWidth: pagesWidth,
            cell: (item: ClassificationError) =>
              item.kind === 'order'
                ? `${formatPagesInOrder(item.expected_pages)} / ${formatPagesInOrder(item.predicted_pages)}`
                : `${formatPages(item.expected_pages)} / ${predictedPages(item)}`,
          },
        ]}
        empty={
          <Box textAlign="center">
            <FormattedMessage {...messages.empty} />
          </Box>
        }
        footer={
          classErrorCount > 0 ? (
            <Box variant="small" color="text-body-secondary">
              <FormattedMessage {...(truncated ? messages.footerAtLeast : messages.footer)} values={{ count: classErrorCount }} />
            </Box>
          ) : undefined
        }
      />
    </Container>
  );
};

export default ClassificationErrorsPanel;
