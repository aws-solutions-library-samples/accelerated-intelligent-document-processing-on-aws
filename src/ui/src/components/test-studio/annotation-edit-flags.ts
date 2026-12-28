// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Pure decisions behind the edit screen and its ground-truth editor: who may edit
 * what, which save path is used, the version transition a session belongs to, and the
 * copy that explains each state.
 *
 * Kept out of the components so each rule is tested as a function rather than by
 * pattern-matching the component source, and so the edit screen can reuse
 * them without importing a page.
 */

import { createIntl, defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

import { PROCESS_CHANGES_LABEL, sharedLabelMessages } from '../common/labels';
import { formatPercent } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';

type Versions = { readonly baseVersion: number; readonly draftVersion: number };

/**
 * The copy that explains each state, for the queue page (AnnotationWorkspace) and the edit
 * screen: worded with the caller's `intl` by the functions below, or formatted by the screen.
 */
export const annotationEditMessages = defineMessages<{
  noReviewRecord: NoMessageValues;
  versionBadge: Versions;
  draftBadgeHover: Versions;
  draftPromptHeader: NoMessageValues;
  draftPromptBody: { readonly processChanges: string };
  groundTruthCanSave: { readonly processChanges: string };
  groundTruthReadOnly: NoMessageValues;
  queueEmptyFiltered: { readonly filter: string };
  queueEmpty: NoMessageValues;
  reviewedHiddenHint: NoMessageValues;
  classListUnavailableDescription: NoMessageValues;
  classListUnavailableConstraint: NoMessageValues;
}>({
  noReviewRecord: {
    id: 'testStudio.annotationEditFlags.noReviewRecord',
    defaultMessage: 'This document has no review record yet — generate draft labels for the test set first.',
    description:
      "Error for saving a review of a test set document that has no review record yet. 'Generate draft labels' names the test set page's action of that name.",
  },
  versionBadge: {
    id: 'testStudio.annotationEditFlags.versionBadge',
    defaultMessage: 'v{baseVersion, number, ::group-off} → v{draftVersion, number, ::group-off}',
    description:
      "Badge on a test set's queue page and on a document's edit page while a draft version is open: the version being left, an arrow, and the version the corrections go into. {baseVersion} and {draftVersion} are version numbers. Keep it as short as the English.",
  },
  draftBadgeHover: {
    id: 'testStudio.annotationEditFlags.draftBadgeHover',
    defaultMessage: 'Corrections go into version v{draftVersion, number, ::group-off}; v{baseVersion, number, ::group-off} is preserved.',
    description:
      "Shown on hover over the version badge (such as 'v1 → v2') on a test set's queue page and a document's edit page. {draftVersion} is the version the corrections go into; {baseVersion} is the version kept unchanged.",
  },
  draftPromptHeader: {
    id: 'testStudio.annotationEditFlags.draftPromptHeader',
    defaultMessage: 'Save keeps a draft',
    description:
      "Bold lead-in of the notice on a test set document's edit page while no draft version is open; a period and the notice body follow. Says that the Save button only keeps a draft.",
  },
  draftPromptBody: {
    id: 'testStudio.annotationEditFlags.draftPromptBody',
    defaultMessage:
      '{processChanges} opens the next version of this set (the current version stays as it is) and writes these labels as reviewed ground truth. Publish version on the test set freezes it.',
    description:
      "Body of the notice on a test set document's edit page while no draft version is open, after the bold 'Save keeps a draft.'. {processChanges} is the name of the edit page's Process Changes button. 'Publish version' names the test set page's action of that name.",
  },
  groundTruthCanSave: {
    id: 'testStudio.annotationEditFlags.groundTruthCanSave',
    defaultMessage: 'Save keeps your changes; {processChanges} writes the ground truth and counts the document as reviewed.',
    description:
      "Closing sentence of the 'already ground truth' notice on a test set document's edit page, for a user who may save the document. {processChanges} is the name of the edit page's Process Changes button.",
  },
  groundTruthReadOnly: {
    id: 'testStudio.annotationEditFlags.groundTruthReadOnly',
    defaultMessage: 'Only its assignee, an Admin or an Author can change it — you can inspect the values below.',
    description:
      "Closing sentence of the 'already ground truth' notice on a test set document's edit page, for a user who may not save the document. Admin and Author are role names.",
  },
  queueEmptyFiltered: {
    id: 'testStudio.annotationEditFlags.queueEmptyFiltered',
    defaultMessage: 'No document matches "{filter}".',
    description: "Empty state of a test set's queue table when the search matches no document. {filter} is the text the user searched for.",
  },
  queueEmpty: {
    id: 'testStudio.annotationEditFlags.queueEmpty',
    defaultMessage: 'No documents to review.',
    description: "Empty state of a test set's queue table when no document is left to review.",
  },
  reviewedHiddenHint: {
    id: 'testStudio.annotationEditFlags.reviewedHiddenHint',
    defaultMessage: 'Reviewed documents are hidden — show them to search those too.',
    description:
      "Hint under the empty state of a test set's queue table, when a search found nothing while the status filter hides reviewed documents.",
  },
  classListUnavailableDescription: {
    id: 'testStudio.annotationEditFlags.classListUnavailableDescription',
    defaultMessage: 'What this section is classified as. The list of valid classes could not be loaded, so it cannot be changed here.',
    description:
      "Help text of a document section's class field in the ground-truth editor, when the list of valid classes could not be loaded.",
  },
  classListUnavailableConstraint: {
    id: 'testStudio.annotationEditFlags.classListUnavailableConstraint',
    defaultMessage:
      'Your role cannot read the configuration profile this set was labelled with, so the valid classes are unknown. An Admin or Author can change the class.',
    description:
      "Note under a document section's class field in the ground-truth editor, when the user's role cannot read the configuration profile. Admin and Author are role names.",
  },
});

/** Words the English shims below, for the edit screen until it formats the messages itself. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/** The role flags these decisions read, as `useUserRole` reports them. */
export interface AnnotationRoles {
  isAdmin: boolean;
  isAuthor: boolean;
  isReviewer: boolean;
  isAnnotator: boolean;
  canAnnotate: boolean;
}

/**
 * The version transition an annotation session is working within.
 *
 * `baseVersion` is the state being left. Publishing it copied its labels to
 * `{testSetId}/versions/{baseVersion}/baseline/`, so they are already safe from this
 * session; `draftVersion` is what this session is producing. Carried in the queue link so a
 * link identifies its own transition.
 */
export interface AnnotationDraft {
  baseVersion: number;
  draftVersion: number;
  snapshotObjectCount?: number | null;
  alreadyOpen?: boolean | null;
}

/** The part of a queue document these decisions read. */
export interface AnnotationSelection {
  reviewObjectKey?: string | null;
  claimedByMe: boolean;
  reviewed: boolean;
}

/**
 * Who the SERVER will accept, per save path — the two differ, and neither matches
 * `canAnnotate`.
 *
 * A document with a review record saves through `completeSectionReview`
 * (`Admin, Annotator` on a test-set document; its Reviewer group covers Production
 * documents only). One without saves through `saveTestSetDocumentSection`
 * (`Admin, Author, Annotator`). So `Author` is refused the first. A Reviewer works
 * Production queues only and is refused both.
 *
 * Gating on `canAnnotate` (Admin | Author | Annotator) offered editing to users the
 * server would refuse: an Annotator would have corrected a class and lost it to an
 * authorization error at save. The server is still what enforces this; these booleans
 * exist so the UI does not invite work it cannot persist.
 */
export const saveCapabilities = (
  roles: AnnotationRoles,
): { canSaveViaReview: boolean; canSaveDirectToBaseline: boolean; canDraft: boolean } => ({
  // completeSectionReview also admits a Reviewer, but only on Production documents: the
  // server refuses a Reviewer-only caller on a test-set document.
  canSaveViaReview: roles.isAdmin || roles.isAnnotator,
  // saveTestSetDocumentSection: an Annotator saves only documents assigned to them.
  canSaveDirectToBaseline: roles.isAdmin || roles.isAuthor || roles.isAnnotator,
  // saveTestSetDocumentSectionDraft: an Author only on authored ground truth.
  canDraft: roles.isAdmin || roles.isAuthor || roles.isAnnotator,
});

export interface AnnotationEditFlags {
  /** Field edits are refused: the server would refuse this save path for these roles. */
  isReadOnly: boolean;
  /** Save through `completeSectionReview` (true) or the editor's direct write (false). */
  saveViaReview: boolean;
  /**
   * The class and page grouping controls. A class correction persists via
   * `reextractTestSetDocument` and a regroup via `updateTestSetDocumentSections`, not
   * through the field-save path, so this is decided separately from `isReadOnly`. It
   * currently comes out the same: both are open to Admin, Author and Annotator on
   * authored ground truth, and to Admin and Annotator on a document with a review copy,
   * where the server refuses an Author every write to the labels because completion is
   * an Admin's or an Annotator's. Kept as its own flag because the two server rules are
   * separate and could diverge.
   */
  canChangeClass: boolean;
  canSaveViaReview: boolean;
  canSaveDirectToBaseline: boolean;
}

/**
 * The editor's gating for one selected document.
 *
 * Draft-first: fields are editable whether or not a draft version is open, and Save keeps
 * the edits as a draft without opening one. Process Changes is what opens the next version,
 * behind a confirmation, so the commitment is explicit without blocking the edits before
 * it. Looking is always allowed.
 *
 * The read-only half is chosen per save path, by role. It used to be `!canAnnotate ||
 * !selected.reviewObjectKey`, so a missing review record forced read-only whatever the
 * role: an Admin opening a document that already carried authored ground truth got a
 * disabled class dropdown under an alert promising they could correct the values
 * ([#674]). The review record gates the review WORKFLOW — claim, release, mark reviewed —
 * not editing.
 *
 * The review API is used only when there IS a review to complete:
 * `completeSectionReview` requires `reviewObjectKey`, so leaving it wired for an
 * authored-ground-truth document would lose the edit at save time.
 */
export const annotationEditFlags = (
  roles: AnnotationRoles,
  selected: Pick<AnnotationSelection, 'reviewObjectKey'>,
): AnnotationEditFlags => {
  const { canSaveViaReview, canSaveDirectToBaseline } = saveCapabilities(roles);
  const saveViaReview = Boolean(selected.reviewObjectKey);
  // A review copy is edited (saved as a draft, then completed) by an Admin or an
  // Annotator: completion has no Author, and a Reviewer does not work test sets.
  const mayEditReviewCopy = canSaveViaReview && (roles.isAdmin || roles.isAnnotator);
  return {
    isReadOnly: saveViaReview ? !mayEditReviewCopy : !canSaveDirectToBaseline,
    saveViaReview,
    canChangeClass: roles.canAnnotate && (!saveViaReview || mayEditReviewCopy),
    canSaveViaReview,
    canSaveDirectToBaseline,
  };
};

/**
 * The English of the backstop's error, which is a `.message` for the log: no screen calls
 * `requireReviewObjectKey` today. A screen that catches it words
 * `annotationEditMessages.noReviewRecord` instead of showing this text.
 */
export const NO_REVIEW_RECORD_MESSAGE = String(annotationEditMessages.noReviewRecord.defaultMessage);

/**
 * The review-save backstop: refuse to call `completeSectionReview` for a document with
 * no review record. The editor's save routing already avoids it; this is what still
 * holds if that routing is ever changed back.
 */
export const requireReviewObjectKey = (selected: Pick<AnnotationSelection, 'reviewObjectKey'> | null): string => {
  if (!selected?.reviewObjectKey) {
    throw new Error(NO_REVIEW_RECORD_MESSAGE);
  }
  return selected.reviewObjectKey;
};

/**
 * The open transition, preferring what the server reported on the queue.
 *
 * Read from `getAnnotationQueue` rather than probed with the mutation: opening a draft
 * records the transition, and publishes an unpublished set's arriving labels, so using it
 * to *find out* whether one exists would commit to a transition merely by visiting the
 * page. `openedDraft` covers the gap between Process Changes opening the version and the
 * next queue refresh returning the same numbers.
 */
export const currentDraft = (
  queue: { draftVersion?: number | null; baseVersion?: number | null } | null,
  openedDraft: AnnotationDraft | null,
): AnnotationDraft | null =>
  queue?.draftVersion != null
    ? { baseVersion: queue.baseVersion ?? queue.draftVersion - 1, draftVersion: queue.draftVersion }
    : openedDraft;

/**
 * How precisely the accuracy estimate may be printed. A tenth of a percent is a claim
 * about the second significant figure, which only a curve measured on this set supports;
 * below that the number moves by whole points per review. Applied to the headline, the
 * projection under it and the quality tier beside them, so the three read as one number.
 */
export const estimateDecimals = (estimateConfidence: string | null | undefined): number => (estimateConfidence === 'measured' ? 1 : 0);

/**
 * `decimals` carries how much precision the number has earned. EstimateConfidence
 * exists "so a cold-start estimate is never rendered with the same authority as a
 * measured one" — one review of a 12-document set moved a displayed 85.1% to 92.2%, a
 * swing two orders of magnitude wider than the digit being shown.
 */
export const formatPct = (fraction: number, locale: Locale, decimals = 1): string =>
  Number.isFinite(fraction) ? formatPercent(fraction, locale, { fractionDigits: decimals }) : '—';

/** The query parameter that names the transition in a queue link: technical, not text. */
const VERSION_QUERY = '?v=';

/**
 * The queue link, carrying the transition it belongs to.
 *
 * Without `?v=`, a shared link means "annotate this set" — which silently becomes a
 * different job once the current transition is published and the next one opens. No
 * `?v=` before a draft exists, because there is no transition yet to name.
 */
export const annotationQueueLink = (origin: string, annotateHref: string, draft: AnnotationDraft | null): string =>
  draft ? `${origin}/${annotateHref}${VERSION_QUERY}${draft.draftVersion}` : `${origin}/${annotateHref}`;

/**
 * A link from a transition that has since closed, or null.
 *
 * Compared against the open draft, not merely "is a version present"; and only an
 * integer names a version — `?v=abc` used to warn about "version abc, which is closed".
 */
export const staleLinkVersion = (requestedVersion: string | null, draft: AnnotationDraft | null): number | null => {
  const requested = requestedVersion && Number.isInteger(Number(requestedVersion)) ? Number(requestedVersion) : null;
  return draft && requested !== null && requested !== draft.draftVersion ? requested : null;
};

type Formatter = Pick<IntlShape, 'formatMessage'>;

/** The `vN → vM` badge of an open transition, on the queue page and in the edit header. */
export const versionBadgeLabel = (intl: Formatter, draft: AnnotationDraft): string =>
  intl.formatMessage(annotationEditMessages.versionBadge, { baseVersion: draft.baseVersion, draftVersion: draft.draftVersion });

/** Hover text for the `vN → vM` badge: where corrections go while a draft version is open. */
export const draftBadgeHoverText = (intl: Formatter, draft: AnnotationDraft): string =>
  intl.formatMessage(annotationEditMessages.draftBadgeHover, { baseVersion: draft.baseVersion, draftVersion: draft.draftVersion });

// shortcut: English for components/edit-screen/test-set-item-edit-model.tsx (PR 1) until it formats versionBadgeLabel; drop it then.
export const versionBadgeText = (draft: AnnotationDraft): string => versionBadgeLabel(englishIntl, draft);

// shortcut: English for components/edit-screen/test-set-item-edit-model.tsx (PR 1) until it formats draftBadgeHoverText; drop it then.
export const draftBadgeHover = (draft: AnnotationDraft): string => draftBadgeHoverText(englishIntl, draft);

/**
 * The edit screen's prompt while no draft version is open: what each step writes. No
 * version numbers, because the queue reports none until a draft version is open.
 */
// shortcut: English for components/edit-screen/test-set-item-edit-model.tsx (PR 1) until it formats annotationEditMessages.draftPromptHeader; drop it then.
export const DRAFT_PROMPT_HEADER = String(annotationEditMessages.draftPromptHeader.defaultMessage);
// shortcut: English for components/edit-screen/test-set-item-edit-model.tsx (PR 1) until it formats annotationEditMessages.draftPromptBody; drop it then.
export const DRAFT_PROMPT_BODY = String(annotationEditMessages.draftPromptBody.defaultMessage).replace(
  '{processChanges}',
  PROCESS_CHANGES_LABEL,
);

/**
 * The closing sentence of the "Already ground truth" alert, by whether this user may save
 * it, with the space that joins it to the alert's first sentence. The direct save counts
 * as a review, so copy denying that would be false.
 */
export const groundTruthAlertSuffixText = (intl: Formatter, canSaveDirectToBaseline: boolean): string =>
  ` ${
    canSaveDirectToBaseline
      ? intl.formatMessage(annotationEditMessages.groundTruthCanSave, {
          processChanges: intl.formatMessage(sharedLabelMessages.processChanges),
        })
      : intl.formatMessage(annotationEditMessages.groundTruthReadOnly)
  }`;

// shortcut: English for components/edit-screen/test-set-item-edit-model.tsx (PR 1) until it formats groundTruthAlertSuffixText; drop it then.
export const groundTruthAlertSuffix = (canSaveDirectToBaseline: boolean): string =>
  groundTruthAlertSuffixText(englishIntl, canSaveDirectToBaseline);

/**
 * The queue rail's empty text. "No documents to review" is wrong when a filter is what
 * emptied the list — the documents are there, the text just does not match one.
 */
export const queueEmptyText = (intl: Formatter, queueFilter: string): string =>
  queueFilter
    ? intl.formatMessage(annotationEditMessages.queueEmptyFiltered, { filter: queueFilter })
    : intl.formatMessage(annotationEditMessages.queueEmpty);

/**
 * Whether the editor may change the CLASS. Defaults to `!isReadOnly`, so a caller that
 * does not distinguish the two capabilities keeps the field-edit behaviour.
 */
export const mayChangeClassFor = (canChangeClass: boolean | undefined, isReadOnly: boolean): boolean => canChangeClass ?? !isReadOnly;

/**
 * True when the class list could not be read, as opposed to being genuinely empty. A
 * denied or failed fetch must not be mistaken for a config that defines no classes: the
 * free-text fallback would hand the role most in need of a constrained vocabulary an
 * unconstrained box, and a typed class no config defines extracts nothing. The field then
 * says `annotationEditMessages.classListUnavailableDescription` and
 * `classListUnavailableConstraint`.
 */
export const isClassListUnavailable = (classOptionCount: number, configError: unknown, configLoading: boolean): boolean =>
  classOptionCount === 0 && (Boolean(configError) || configLoading);
