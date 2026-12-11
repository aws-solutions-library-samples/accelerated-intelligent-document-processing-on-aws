// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Review results, read-only, on a production review item: what a submitted item
// recorded (its outcome, who submitted it, through which channel and when, the
// questionnaire version it answered, and the versions of the document and of each
// section's extracted data it showed), and the results of the document's earlier items
// in its current processing, with the notes people left on them. An earlier item may
// belong to another queue, whose questions this page doesn't have, so its answers are
// listed by key, with the labels of choice answers the result records. Everything a
// result holds is shown as plain text.
import React from 'react';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import { Box, Container, ExpandableSection, Header, KeyValuePairs, SpaceBetween } from '@cloudscape-design/components';

import { useFormatters } from '../../i18n/format';
import { AnswerText } from './QuestionnairePanel';
import { eventText } from '../review-queues/ReviewHistoryModal';
import type { AnswerValue, EarlierResult, ResultNote, ReviewResult } from './questionnaire';

const messages = defineMessages<{
  resultHeader: NoMessageValues;
  outcome: NoMessageValues;
  complete: NoMessageValues;
  rejected: NoMessageValues;
  submittedBy: NoMessageValues;
  via: NoMessageValues;
  viaWebUi: NoMessageValues;
  viaApi: NoMessageValues;
  viaSdk: NoMessageValues;
  viaCli: NoMessageValues;
  submittedAt: NoMessageValues;
  questionnaireVersion: NoMessageValues;
  versionValue: { readonly version: number };
  content: NoMessageValues;
  documentVersion: { readonly key: string; readonly version: string };
  sectionVersion: { readonly id: string; readonly version: string };
  noVersion: NoMessageValues;
  sectionsTruncated: NoMessageValues;
  earlierHeader: { readonly count: number };
  earlierDescription: NoMessageValues;
  earlierItem: { readonly queue: string; readonly outcome: string };
  answers: NoMessageValues;
  noAnswers: NoMessageValues;
  notes: NoMessageValues;
  note: { readonly actor: string; readonly event: string; readonly note: string };
}>({
  resultHeader: {
    id: 'questionnaire.result.header',
    defaultMessage: 'Submitted result',
    description: "Heading of the read-only summary of a submitted review item's result, on its edit page.",
  },
  outcome: { id: 'questionnaire.result.outcome', defaultMessage: 'Outcome', description: "Label of a review result's outcome." },
  complete: {
    id: 'questionnaire.result.complete',
    defaultMessage: 'Complete',
    description: 'Outcome of a review result: the review was completed.',
  },
  rejected: {
    id: 'questionnaire.result.rejected',
    defaultMessage: 'Rejected',
    description: 'Outcome of a review result: the document was rejected.',
  },
  submittedBy: {
    id: 'questionnaire.result.submittedBy',
    defaultMessage: 'Submitted by',
    description: 'Label of the user who submitted a review result.',
  },
  via: {
    id: 'questionnaire.result.via',
    defaultMessage: 'Through',
    description: 'Label of the channel a review result was submitted through.',
  },
  viaWebUi: { id: 'questionnaire.result.viaWebUi', defaultMessage: 'Web UI', description: 'Channel of a review result: the web UI.' },
  viaApi: { id: 'questionnaire.result.viaApi', defaultMessage: 'API', description: 'Channel of a review result: the API.' },
  viaSdk: { id: 'questionnaire.result.viaSdk', defaultMessage: 'SDK', description: 'Channel of a review result: the SDK.' },
  viaCli: {
    id: 'questionnaire.result.viaCli',
    defaultMessage: 'CLI',
    description: 'Channel of a review result: the command-line interface.',
  },
  submittedAt: {
    id: 'questionnaire.result.submittedAt',
    defaultMessage: 'Submitted',
    description: 'Label of the date and time a review result was submitted.',
  },
  questionnaireVersion: {
    id: 'questionnaire.result.questionnaireVersion',
    defaultMessage: 'Questionnaire version',
    description: 'Label of the questionnaire version a review result answered.',
  },
  versionValue: {
    id: 'questionnaire.result.versionValue',
    defaultMessage: 'Version {version, number}',
    description: 'A questionnaire version. {version} is its number.',
  },
  content: {
    id: 'questionnaire.result.content',
    defaultMessage: 'What the item showed',
    description: "Label of the versions of the document and of its sections' extracted data that a review item showed.",
  },
  documentVersion: {
    id: 'questionnaire.result.documentVersion',
    defaultMessage: '{key}, version {version}',
    description: "The document a review item showed. {key} is its object key; {version} is the document's S3 version id.",
  },
  sectionVersion: {
    id: 'questionnaire.result.sectionVersion',
    defaultMessage: 'Section {id}: extracted data version {version}',
    description: 'A section a review item showed. {id} is the section id; {version} is the S3 version id of its extracted data.',
  },
  noVersion: {
    id: 'questionnaire.result.noVersion',
    defaultMessage: 'not recorded',
    description: 'In place of a version id that a review result did not record.',
  },
  sectionsTruncated: {
    id: 'questionnaire.result.sectionsTruncated',
    defaultMessage: 'More sections were shown than the result lists.',
    description: 'Under the sections of a review result that lists only some of them.',
  },
  earlierHeader: {
    id: 'questionnaire.result.earlierHeader',
    defaultMessage: '{count, plural, one {Earlier result (#)} other {Earlier results (#)}}',
    description: "Heading of the read-only results of the document's earlier review items. {count} is how many.",
  },
  earlierDescription: {
    id: 'questionnaire.result.earlierDescription',
    defaultMessage: "What was recorded on this document's earlier review items since it was last processed, oldest first.",
    description: 'Description under the Earlier results heading.',
  },
  earlierItem: {
    id: 'questionnaire.result.earlierItem',
    defaultMessage: '{queue}: {outcome}',
    description:
      'Heading of one earlier review result. {queue} is the id of the queue it was answered in; {outcome} is Complete or Rejected.',
  },
  answers: {
    id: 'questionnaire.result.answers',
    defaultMessage: 'Answers',
    description: 'Heading of the answers of an earlier review result.',
  },
  noAnswers: {
    id: 'questionnaire.result.noAnswers',
    defaultMessage: 'No answers recorded.',
    description: 'Shown for an earlier review result that holds no answers.',
  },
  notes: {
    id: 'questionnaire.result.notes',
    defaultMessage: 'Notes',
    description: 'Heading of the notes people left on an earlier review item.',
  },
  note: {
    id: 'questionnaire.result.note',
    defaultMessage: '{actor} ({event}): {note}',
    description:
      "One note left on an earlier review item. {actor} is who left it, {event} what they did (the review history's name for the event, such as Released), {note} the note.",
  },
});

const outcomeText = (outcome: string, intl: IntlShape): string =>
  outcome === 'complete' ? intl.formatMessage(messages.complete) : outcome === 'rejected' ? intl.formatMessage(messages.rejected) : outcome;

const viaText = (via: string | undefined, intl: IntlShape): string => {
  switch (via) {
    case 'web_ui':
      return intl.formatMessage(messages.viaWebUi);
    case 'api':
      return intl.formatMessage(messages.viaApi);
    case 'sdk':
      return intl.formatMessage(messages.viaSdk);
    case 'cli':
      return intl.formatMessage(messages.viaCli);
    default:
      return via ?? '';
  }
};

/** Who, how and when, the questionnaire version and the content versions of a result. */
const ResultPairs = ({ result }: { result: ReviewResult }): React.JSX.Element => {
  const intl = useIntl();
  const { formatDateTime } = useFormatters();
  const at = result.submitted_at ? new Date(result.submitted_at) : null;
  const none = intl.formatMessage(messages.noVersion);
  return (
    <KeyValuePairs
      columns={2}
      items={[
        { label: intl.formatMessage(messages.outcome), value: outcomeText(result.outcome, intl) },
        { label: intl.formatMessage(messages.submittedBy), value: result.submitted_by?.user ?? '' },
        { label: intl.formatMessage(messages.via), value: viaText(result.submitted_by?.via, intl) },
        {
          label: intl.formatMessage(messages.submittedAt),
          value: at && !Number.isNaN(at.getTime()) ? formatDateTime(at) : (result.submitted_at ?? ''),
        },
        {
          label: intl.formatMessage(messages.questionnaireVersion),
          value: result.questionnaire ? intl.formatMessage(messages.versionValue, { version: result.questionnaire.version }) : '',
        },
        ...(result.content.length === 0
          ? []
          : [
              {
                label: intl.formatMessage(messages.content),
                value: (
                  <SpaceBetween size="xxxs">
                    {result.content.map((part) => (
                      <SpaceBetween key={`${part.type}:${part.key ?? ''}`} size="xxxs">
                        <Box>
                          {intl.formatMessage(messages.documentVersion, { key: part.key ?? part.type, version: part.version || none })}
                        </Box>
                        {(part.sections ?? []).map((s) => (
                          <Box key={s.id} variant="small">
                            {intl.formatMessage(messages.sectionVersion, { id: s.id, version: s.data_version || none })}
                          </Box>
                        ))}
                        {part.sections_truncated && (
                          <Box variant="small">
                            <FormattedMessage {...messages.sectionsTruncated} />
                          </Box>
                        )}
                      </SpaceBetween>
                    ))}
                  </SpaceBetween>
                ),
              },
            ]),
      ]}
    />
  );
};

/** A submitted item's result: the summary; its answers are shown by the read-only Questionnaire panel. */
export const SubmittedResult = ({ result }: { result: ReviewResult }): React.JSX.Element => {
  const intl = useIntl();
  return (
    <Container header={<Header variant="h2">{intl.formatMessage(messages.resultHeader)}</Header>}>
      <ResultPairs result={result} />
    </Container>
  );
};

/** Each note with a key unique in its list, even for two notes alike. */
const keyedNotes = (notes: ResultNote[]): { key: string; note: ResultNote }[] => {
  const seen = new Map<string, number>();
  return notes.map((note) => {
    const base = `${note.at}:${note.event}:${note.actor}`;
    const n = (seen.get(base) ?? 0) + 1;
    seen.set(base, n);
    return { key: `${base}:${n}`, note };
  });
};

/** An answer of an earlier result, by its key: a choice answer shows the label the result recorded. */
const recordedAnswer = (result: ReviewResult, key: string, value: AnswerValue): AnswerValue => {
  const label = result.labels[key];
  if (typeof label === 'string' && typeof value === 'string') return label;
  if (Array.isArray(label) && Array.isArray(value)) return label.map((l, i) => l || value[i]);
  return value;
};

/** The results of the document's earlier items in its current processing, oldest first. */
export const EarlierResults = ({ entries }: { entries: EarlierResult[] }): React.JSX.Element | null => {
  const intl = useIntl();
  if (entries.length === 0) return null;
  return (
    <ExpandableSection
      variant="container"
      headerText={intl.formatMessage(messages.earlierHeader, { count: entries.length })}
      headerDescription={intl.formatMessage(messages.earlierDescription)}
    >
      <SpaceBetween size="l">
        {entries.map(({ result, notes }) => {
          const answered = Object.entries(result.answers);
          return (
            <SpaceBetween key={`${result.queue}:${result.cycle_id}`} size="s">
              <Header variant="h3">
                {intl.formatMessage(messages.earlierItem, { queue: result.queue, outcome: outcomeText(result.outcome, intl) })}
              </Header>
              <ResultPairs result={result} />
              <Box variant="h4">
                <FormattedMessage {...messages.answers} />
              </Box>
              {answered.length === 0 ? (
                <Box color="text-body-secondary">
                  <FormattedMessage {...messages.noAnswers} />
                </Box>
              ) : (
                <KeyValuePairs
                  columns={2}
                  items={answered.map(([key, value]) => ({
                    label: key,
                    value: <AnswerText value={recordedAnswer(result, key, value)} />,
                  }))}
                />
              )}
              {notes.length > 0 && (
                <>
                  <Box variant="h4">
                    <FormattedMessage {...messages.notes} />
                  </Box>
                  {keyedNotes(notes).map(({ key, note: n }) => (
                    <Box key={key} variant="p">
                      <span style={{ whiteSpace: 'pre-wrap' }}>
                        {intl.formatMessage(messages.note, {
                          actor: n.actor ?? '',
                          event: n.event ? eventText(intl, n.event) : '',
                          note: n.note ?? '',
                        })}
                      </span>
                    </Box>
                  ))}
                </>
              )}
            </SpaceBetween>
          );
        })}
      </SpaceBetween>
    </ExpandableSection>
  );
};
