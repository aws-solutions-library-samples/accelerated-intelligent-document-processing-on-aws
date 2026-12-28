// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The edit page's model: everything the page shows and does for one document, in one
// shape for every mode (a direct edit, a Production queue item, a Test Studio item).
// Each mode's model hook builds it from its I/O adapter; EditPage renders it and holds
// no mode-specific code. Types only.
import type React from 'react';
import type { BreadcrumbGroupProps } from '@cloudscape-design/components';

import type { ReviewItemDetail } from '../../graphql/generated/operation-types';
import type { ConfigClassOption } from '../common/config-class-options';
import type { GroupedSection } from '../common/section-grouping';
import type { EditAction, EditActionsProps } from './EditScreen';
import type { EditorNotice } from './EditorNotices';
import type { SectionEditorContext } from './SectionEditor';
import type { LoadedSection, ReviewPage, ReviewSectionRef } from './types';
import type { SectionEvaluation } from './use-section-evaluation';

export type ReviewActivity = ReviewItemDetail['history'];
export type EditorSlot = (ctx: SectionEditorContext) => React.ReactNode;

/** Where the page goes once an action has finished the work. `to` is already resolved for the caller (useLeavePath applied). */
export interface EditExit {
  to: string;
  message: string;
  /** WorkItem.id dropped from Home › Tasks at once. */
  workItemId?: string;
}

export interface EditNavigation {
  /** The breadcrumbs, by where the page was opened from (see review-queues/breadcrumbs.ts). */
  trail: BreadcrumbGroupProps.Item[];
  /** Side-navigation entry to highlight. null = none; undefined = derived from the URL. */
  activeHref?: string | null;
}

export interface EditDocumentHeader {
  /** documentName(objectKey). */
  title: string;
  /** In parentheses after the title. */
  status: string | null;
  /** The full object key, shown under the title unless `hideObjectKey`. */
  objectKey: string;
  /** No key under the title: a case item's key names no document, and its title names the case. */
  hideObjectKey?: boolean;
  /** What View shows in the editor's place; null = no Edit | View switch. */
  source: { objectKey: string; bucket?: string } | null;
  /** Summary in Reports; omitted = no Summary item. */
  summary?: { reportUri?: string; unavailableReason?: string };
  /**
   * Policy Rule Validation Summary in Reports; omitted = no such item. `reportUri` is the
   * document's policy rule validation report; without one the item stays in the menu,
   * disabled with `unavailableReason`.
   */
  ruleValidation?: { reportUri?: string; unavailableReason?: string };
  /** Offer Processing Report. */
  offerReport: boolean;
  /** After the status: a badge with hover text (Test Studio: the open version's `vN → vM`). */
  badge?: { text: string; hover: string };
}

/** The bar's buttons and menu items (EditActionsProps' show/disabled fields), owned by the model. */
export type EditBar = Pick<
  EditActionsProps,
  | 'showSave'
  | 'saveDisabledReason'
  | 'showCancel'
  | 'cancelDisabledReason'
  | 'showSkip'
  | 'skipDisabledReason'
  | 'showReject'
  | 'rejectDisabledReason'
  | 'rejectHint'
  | 'showClaim'
  | 'showRegroup'
  | 'regroupDisabledReason'
  | 'showBaseline'
  | 'baselineDisabledReason'
  | 'primaryDisabledReason'
  | 'primaryHint'
  | 'primaryLabel'
  | 'showRefresh'
  | 'refreshDisabledReason'
> & { offerHistory: boolean };

export interface EditEditor {
  sections: ReviewSectionRef[];
  pages: ReviewPage[];
  pagesLoading?: boolean;
  /** Fields are read-only. True whenever `readOnlyReason` is set. */
  readOnly: boolean;
  /**
   * Why the fields are read-only, shown as the page's first notice. With `claim` (and the
   * bar's Claim shown) the notice offers Claim; `readOnlyAction` is any other unlock
   * action the mode offers (Production: Take over).
   */
  readOnlyReason?: string;
  readOnlyAction?: React.ReactNode;
  loadSection: (sectionId: string) => Promise<LoadedSection>;
  saveSection: (sectionId: string, data: Record<string, unknown>) => Promise<void | Record<string, unknown>>;
  onSaved?: (sectionId: string) => void;
  onLoaded?: (sectionId: string, data: Record<string, unknown>) => void;
  reloadToken?: number;
  /** `?section=`. */
  initialSectionId?: string | null;
  /** `?field=`. */
  focusFieldPath?: string | null;
  buildFieldLink?: ((fieldPath: string) => string) | null;
  autosaveMs?: number;
  confirmSectionSwitch?: boolean;
  mergedConfig?: Record<string, unknown>;
  evaluation?: SectionEvaluation;
  defaultFilter?: 'none' | 'confidence-alerts';
  /**
   * Offer Add item, remove item and Add field from the class schema (SectionEditor's
   * `structureEdits`). Set by the Test Studio item only: annotation builds ground truth,
   * and a review corrects the values a run extracted.
   */
  structureEdits?: boolean;
  unsavedChangesMessage?: string;
  /** Mode-specific editor content (Test Studio: the pages-moved warning, the re-extract notice and pages field, the no-fields text, the page-image notices). */
  slots?: { headerExtras?: EditorSlot; classSlot?: EditorSlot; emptyFieldsSlot?: EditorSlot; pagesNotice?: React.ReactNode };
  /** Shown when there are no sections. */
  emptyText: string;
}

export interface EditBoard {
  pages: { kind: 'thumbnails'; pages: ReviewPage[] } | { kind: 'rendered'; pages: { id: number; imageUri: string }[] };
  /** Every section of the document in board terms; the open section's unsaved class is taken from openData. */
  sections: (openSectionId: string | null, openData: Record<string, unknown> | null) => GroupedSection[];
  classOptions?: ConfigClassOption[];
  canChangeClass: boolean;
  consequence: React.ReactNode;
  /** Before opening (an Admin claims an unassigned Production item); false keeps it closed. */
  beforeOpen?: () => Promise<boolean>;
  /** Persist. Resolves the success toast (or null); throws with the message shown inside the board. */
  save: (next: GroupedSection[]) => Promise<string | null>;
  /**
   * Offer Save and Re-extract (the document page): why it can't run for the sections a
   * draft changes, and the re-extract of those sections once the grouping is saved, which
   * resolves the success toast and throws with the reason it failed.
   */
  reextract?: {
    disabledReason: (changed: GroupedSection[]) => string | undefined;
    run: (changed: GroupedSection[]) => Promise<string>;
  };
}

/** Release: give the item back to its queue unfinished, for a reason from its release list. */
export interface EditRelease {
  header: string;
  reasons: string[];
  body: React.ReactNode;
  run: (reason: string, reviewNote?: string) => Promise<EditExit>;
}

/** Reject: end the review with the document rejected, for a reason from the queue's list. */
export interface EditReject {
  header: string;
  reasons: string[];
  body: React.ReactNode;
  /** The label of the button that confirms the reason. */
  confirmLabel: string;
  run: (reason: string, reviewNote?: string) => Promise<EditExit>;
}

/** Send back: discard the review and process the document again. The server decides where the run starts. */
export interface EditSendBack {
  run: (reviewNote?: string) => Promise<EditExit>;
}

/** One entry of a queue's accepted or rerouted reason list; `target` is a reroute's target. */
export interface ReviewReasonChoice {
  key: string;
  label: string;
  target?: string | null;
}

/**
 * How a review ends on Complete: accepted, or rerouted with a reroute reason (routing then
 * decides where the document goes), with the reason's key and a review note.
 */
export interface ReviewEnding {
  result: 'accepted' | 'rerouted';
  reason?: string;
  reviewNote?: string;
}

/**
 * What Process Changes asks first, after saving the open section's edits: the reprocessing
 * it triggers (direct edit; the dialog shows the steps the server says the run will do,
 * which it reads for the document on the page), the new test-set version it opens (Test
 * Studio, no draft version open yet), or how the review ends (a Production item: complete
 * it, or send the document back). The review's dialog shows what each ending runs, which
 * it reads for the item: the document's `objectKey` and the `cycleId` of the review it is in.
 */
export type EditProcessConfirm =
  | { kind: 'reprocess' }
  | { kind: 'version' }
  | {
      kind: 'review-completion';
      objectKey: string;
      cycleId: string;
      /** A case item's ending runs nothing here: no plan is read (omitted: a document's item). */
      subject?: 'document' | 'case';
      /** The queue's accepted reasons; empty = none asked. */
      acceptedReasons: readonly ReviewReasonChoice[];
      /** The queue's reroute reasons; empty = no reroute offered. */
      reroutedReasons: readonly ReviewReasonChoice[];
    };

export interface EditProcess {
  /**
   * Why the action can't go ahead yet (a required question unanswered), checked before
   * anything is saved or asked; shown as the page's error. null or omitted: it can.
   */
  precheck?: () => string | null;
  /** Ask first; omitted = run at once. */
  confirm?: EditProcessConfirm;
  /** `ending`: how a review ends, from the review-completion dialog; other modes ignore it. */
  run: (ending?: ReviewEnding) => Promise<EditExit | null>;
}

export interface EditFailures {
  surface: 'notice' | 'flash';
  /** Text for a failed action; null = reported elsewhere (Production's "assigned just now" notice). */
  describe: (action: EditAction, err: unknown) => string | null;
  /** After a failed action, e.g. re-read the item. */
  after?: (action: EditAction) => void;
}

export interface EditReady {
  kind: 'ready';
  header: EditDocumentHeader;
  notices: readonly (EditorNotice | false | null | undefined)[];
  /** Production: the item's Review information panel. */
  context?: React.ReactNode;
  /** Beside the editor (or the content): a production item's Questionnaire panel. */
  aside?: React.ReactNode;
  /** In the editor's place when `editor` is null: what the item shows instead (its pages only, or nothing). */
  content?: React.ReactNode;
  bar: EditBar;
  /** null: nothing to edit here (Test Studio without TestSetBucket). */
  editor: EditEditor | null;
  board: EditBoard | null;
  history: EditHistory;
  release?: EditRelease;
  /** Production: reject the document. Offered with the bar's Reject. */
  reject?: EditReject;
  /** Production: send the document back, from the review-completion dialog. */
  sendBack?: EditSendBack;
  process: EditProcess;
  /** Resolves the success toast. */
  claim?: () => Promise<string>;
  /** Use As Evaluation Baseline; resolves the toast. */
  baseline?: () => Promise<string>;
  /** Toast after Save. */
  savedMessage?: string;
  /** Refresh: re-read the document (and item); throws when the read fails. */
  refresh?: () => Promise<void>;
  cancelTo: string;
  failures: EditFailures;
}

/**
 * What History shows: a document's History report, read from its history on the server
 * (a direct edit, a production item); or, for the Test Studio label editor, which has no
 * document history, the open section's field edits and the review activity given here.
 */
export type EditHistory = { objectKey: string } | { reviewActivity: ReviewActivity; baseline?: Record<string, unknown> | null };

export interface EditLoading {
  kind: 'loading';
  text: string;
}

export interface EditFailure {
  kind: 'failure';
  type: 'warning' | 'error';
  header: string;
  body: React.ReactNode;
  retry?: () => void;
}

export interface EditModel {
  navigation: EditNavigation;
  state: EditLoading | EditFailure | EditReady;
}
