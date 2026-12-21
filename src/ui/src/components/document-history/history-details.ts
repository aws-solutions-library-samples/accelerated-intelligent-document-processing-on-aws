// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What a document history entry's details say, for the History report: one summary line
// each (the queue's details as the review item's history reads them, then the document
// events' own), the note (shown through TruncatedText), the review result a result event
// recorded (`details.review`, snake_case as the server stores it), and the field changes
// of a `field_edited` entry, as History › Field Edits rows. An `overridden_by_routing`
// entry lists the keys of the settings it changed (`details.override_keys`), not their values.
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

import type { ReviewResultEntry } from '../../graphql/generated/operation-types';
import { statusLabel } from '../common/object-status-renderer';
import { APPLIES_TO_PREDICTION, otherKeyRows, type FieldEditRow } from '../edit-screen/FieldEditsTable';
import { entryDetailLines } from '../review-queues/ReviewHistoryModal';
import type { DocumentHistoryEntry } from './history-api';

const messages = defineMessages<{
  section: { readonly section: string };
  fieldCount: { readonly count: number };
  runStatus: { readonly status: string };
  sections: { readonly sections: string };
  pages: { readonly pages: string };
  profiles: { readonly from: string; readonly to: string };
  toProfile: { readonly to: string };
  notRunAborted: NoMessageValues;
  notRunUnreadable: NoMessageValues;
  notRunRunEnded: { readonly status: string };
  notRunRefused: { readonly why: string };
  overrideKeys: { readonly keys: string };
}>({
  section: {
    id: 'documentHistory.detail.section',
    defaultMessage: 'Section {section}',
    description: 'Details of an entry in a document\'s History: the section the event was about. {section} is its id, e.g. "2".',
  },
  fieldCount: {
    id: 'documentHistory.detail.fieldCount',
    defaultMessage: '{count, plural, one {# field changed} other {# fields changed}}',
    description: "Details of a Fields edited entry in a document's History: how many field values the save changed.",
  },
  runStatus: {
    id: 'documentHistory.detail.runStatus',
    defaultMessage: 'Status: {status}',
    description:
      "Details of a Processing run finished entry in a document's History: the status the run ended with, such as Completed or Failed.",
  },
  sections: {
    id: 'documentHistory.detail.sections',
    defaultMessage: 'Sections: {sections}',
    description: "Details of an entry in a document's History: the sections the change was about. {sections} is the list of their ids.",
  },
  pages: {
    id: 'documentHistory.detail.pages',
    defaultMessage: 'Pages: {pages}',
    description: "Details of an entry in a document's History: the pages the change was about. {pages} is the list of their numbers.",
  },
  profiles: {
    id: 'documentHistory.detail.profiles',
    defaultMessage: 'Profile: {from} → {to}',
    description:
      "Details of a Run again by a routing rule entry in a document's History: the configuration profile of the run that ended ({from}) and the one the document runs again under ({to}).",
  },
  toProfile: {
    id: 'documentHistory.detail.toProfile',
    defaultMessage: 'Profile: {to}',
    description:
      "Details of a Run again by a routing rule entry in a document's History, when the profile of the run that ended is not recorded: the configuration profile the document runs again under.",
  },
  notRunAborted: {
    id: 'documentHistory.detail.notRunAborted',
    defaultMessage: 'Not started: the document was aborted.',
    description: "Details of a Run again by a routing rule: not started entry in a document's History: why the run did not start.",
  },
  notRunUnreadable: {
    id: 'documentHistory.detail.notRunUnreadable',
    defaultMessage: 'Not started: the request the run left could not be read.',
    description:
      "Details of a Run again by a routing rule: not started entry in a document's History: the request the routing rule left could not be read, for example during a stack update.",
  },
  notRunRunEnded: {
    id: 'documentHistory.detail.notRunRunEnded',
    defaultMessage: 'Not started: the run ended as {status}.',
    description:
      "Details of a Run again by a routing rule: not started entry in a document's History: the run ended before the next one could be queued. {status} is the status it ended with, such as Failed.",
  },
  notRunRefused: {
    id: 'documentHistory.detail.notRunRefused',
    defaultMessage: 'Not started: {why}',
    description:
      "Details of a Run again by a routing rule: not started entry in a document's History: the profile could no longer be used. {why} is the server's explanation, in English.",
  },
  overrideKeys: {
    id: 'documentHistory.detail.overrideKeys',
    defaultMessage: 'Settings changed: {keys}',
    description:
      "Details of a Run again by a routing rule or a Settings changed by a routing rule entry in a document's History: the configuration settings the routing rule changed, for the run it asked for or for the rest of this run, by name, such as extraction.model. {keys} is the list of names.",
  },
});

/** The events a routing rule's run_from action records, whose details are the routing record. */
const RERUN_EVENTS = new Set(['rerun_by_routing', 'rerun_by_routing_not_run']);

/** The run statuses a not-started rerun can name as its reason, lower-case as the server stores them. */
const RUN_ENDED_REASONS = new Set(['failed', 'timed_out']);

/**
 * The lines of a routing rule's run_from entry: the profiles, the settings it changed
 * by name, and for one that was not started, why. The routing record's input values
 * are never shown, as they can hold extracted values, and nor are the settings'
 * values: the entry keeps them as the audit record.
 */
const rerunLines = (intl: IntlShape, entry: DocumentHistoryEntry, details: Details): string[] => {
  const lines: string[] = [];
  const from = text(details.from_profile);
  const to = text(details.to_profile);
  if (from && to) lines.push(intl.formatMessage(messages.profiles, { from, to }));
  else if (to) lines.push(intl.formatMessage(messages.toProfile, { to }));
  const overrides = record(details.overrides) ?? record(record(details.routed_by)?.overrides);
  const keys = overrides ? Object.keys(overrides).sort() : [];
  if (keys.length > 0) lines.push(intl.formatMessage(messages.overrideKeys, { keys: intl.formatList(keys, { type: 'conjunction' }) }));
  if (entry.event !== 'rerun_by_routing_not_run') return lines;
  const reason = text(details.reason);
  if (reason === 'aborted') lines.push(intl.formatMessage(messages.notRunAborted));
  else if (reason === 'unreadable') lines.push(intl.formatMessage(messages.notRunUnreadable));
  else if (reason && RUN_ENDED_REASONS.has(reason)) {
    lines.push(intl.formatMessage(messages.notRunRunEnded, { status: statusLabel(reason.toUpperCase(), intl) }));
  } else {
    const why = text(details.message);
    if (why) lines.push(intl.formatMessage(messages.notRunRefused, { why }));
  }
  return lines;
};

type Details = Record<string, unknown>;

const text = (value: unknown): string | undefined => (typeof value === 'string' && value !== '' ? value : undefined);
const record = (value: unknown): Details | undefined =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Details) : undefined;

/** The ids in a list of section ids or page numbers; undefined when it holds none. */
const ids = (value: unknown): string[] | undefined => {
  const one = (v: unknown): string | undefined => (typeof v === 'number' ? String(v) : text(v));
  const items = Array.isArray(value)
    ? value.map((v) => {
        const item = record(v);
        // The server stores { section_id } / { page_id } objects (snake_case); bare ids are accepted too.
        return one(v) ?? one(item?.id ?? item?.section_id ?? item?.sectionId ?? item?.page_id ?? item?.pageId);
      })
    : [];
  const present = items.filter((v): v is string => !!v);
  return present.length > 0 ? present : undefined;
};

/** An entry's details as an object; `{}` when it has none or they do not parse. */
export const historyDetails = (entry: Pick<DocumentHistoryEntry, 'details'>): Details => {
  if (!entry.details) return {};
  try {
    return record(JSON.parse(entry.details)) ?? {};
  } catch {
    return {};
  }
};

/** The review result a result event recorded, in the shape ReviewResultsTable lists; null for any other entry. */
export const historyReviewResult = (entry: DocumentHistoryEntry): ReviewResultEntry | null => {
  const review = record(historyDetails(entry).review);
  const result = text(review?.review_result);
  if (!review || !result) return null;
  return {
    reviewResult: result,
    reviewReason: text(review.review_reason) ?? null,
    reviewReasonLabel: text(review.review_reason_label) ?? null,
    reviewTarget: text(review.review_target) ?? null,
    reviewNote: text(review.review_note) ?? null,
    reviewedBy: text(review.reviewed_by) ?? entry.actor ?? null,
    reviewedAt: text(review.reviewed_at) ?? entry.at,
    reviewQueue: text(review.review_queue) ?? null,
    reviewQueueName: text(review.review_queue_name) ?? null,
  };
};

/** The note given with the event (a release or reject note, a review note); undefined when none. */
export const historyNote = (entry: DocumentHistoryEntry): string | undefined => {
  const details = historyDetails(entry);
  return text(details.note) ?? text(record(details.review)?.review_note);
};

/**
 * What an entry's details say, one line each: the lines the review item's history shows
 * (queue, routing rule, reasons, steps, the review result), then the document events'
 * own (section, fields changed, run status, sections, pages and settings changed). The
 * note is not a line.
 */
export const historyDetailLines = (intl: IntlShape, entry: DocumentHistoryEntry): string[] => {
  const details = historyDetails(entry);
  const review = record(details.review);
  const rerun = RERUN_EVENTS.has(entry.event);
  const routedBy = rerun ? record(details.routed_by) : undefined;
  // The queue's details as the review item's history reads them: a reprocess's `start` is
  // its start step, and a result event's result is in `details.review`. A routing rule's
  // run_from entry names its start as `start_at`, and its rule in the routing record; its
  // `reason` is a code, said in its own line below.
  const queueDetails = {
    ...details,
    start_step: details.start_step ?? details.start ?? details.start_at,
    result: details.result ?? review?.review_result,
    note: undefined,
    ...(rerun
      ? { rule_id: text(routedBy?.rule_id) ?? (routedBy ? '' : undefined), rule_label: routedBy?.rule_label, reason: undefined }
      : {}),
  };
  const lines = entryDetailLines(intl, { at: entry.at, event: entry.event, actor: entry.actor, details: JSON.stringify(queueDetails) });
  if (rerun) lines.push(...rerunLines(intl, entry, details));
  const section = text(details.section_id) ?? text(details.sectionId);
  if (section) lines.push(intl.formatMessage(messages.section, { section }));
  if (typeof details.change_count === 'number') lines.push(intl.formatMessage(messages.fieldCount, { count: details.change_count }));
  if (entry.event === 'run_finished' && text(details.status)) {
    lines.push(intl.formatMessage(messages.runStatus, { status: statusLabel(text(details.status), intl) }));
  }
  const sections = ids(details.sections);
  if (sections) lines.push(intl.formatMessage(messages.sections, { sections: intl.formatList(sections, { type: 'conjunction' }) }));
  const pages = ids(details.pages);
  if (pages) lines.push(intl.formatMessage(messages.pages, { pages: intl.formatList(pages, { type: 'conjunction' }) }));
  const settings = Array.isArray(details.override_keys) ? details.override_keys.filter((key): key is string => !!text(key)) : [];
  if (settings.length > 0)
    lines.push(intl.formatMessage(messages.overrideKeys, { keys: intl.formatList(settings, { type: 'conjunction' }) }));
  return lines;
};

/** The run or the review cycle an entry belongs to, as a short id; undefined when neither. */
export const historyRunOrCycle = (entry: DocumentHistoryEntry): string | undefined => {
  if (entry.cycleId) return entry.cycleId;
  // A run id may be an execution ARN: its last part names the run.
  return entry.runId ? entry.runId.split(':').pop() : undefined;
};

/**
 * The field changes of `field_edited` entries, one row per changed field, in the entries' order,
 * then one row with no values per top-level key the save changed outside the extracted values.
 */
export const historyFieldEditRows = (entries: readonly DocumentHistoryEntry[]): FieldEditRow[] =>
  entries
    .filter((entry) => entry.event === 'field_edited')
    .flatMap((entry) => {
      const details = historyDetails(entry);
      const changes = Array.isArray(details.changes) ? details.changes.map(record).filter((c): c is Details => !!c) : [];
      const base = { at: entry.at, by: entry.actor ?? null, section: text(details.section_id), appliesTo: APPLIES_TO_PREDICTION };
      const fieldRows = changes.map((change, i) => ({
        ...base,
        id: `${entry.id}-${i}`,
        field: text(change.field) ?? '',
        from: change.from,
        to: change.to,
        hasValues: 'from' in change || 'to' in change,
      }));
      return [...fieldRows, ...otherKeyRows(details.other_changed_keys, base, entry.id)];
    });
