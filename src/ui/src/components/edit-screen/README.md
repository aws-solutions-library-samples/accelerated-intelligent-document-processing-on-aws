# The edit page

Developer notes for `src/ui/src/components/edit-screen/`. What users see is described in
[docs/web-ui.md](../../../../../docs/web-ui.md).

A document is edited on one page, in one of three modes: a **direct edit** of any
processed document, a **Production** review-queue item, and a **Test Studio** item. The
page itself holds no mode-specific code; each mode supplies a model that the page
renders.

## The pieces

| Piece               | File                                                   | What it does                                                                                                                                                                                                                                                                                                                                  |
| ------------------- | ------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| The page            | [`EditPage.tsx`](EditPage.tsx)                         | Renders an `EditModel`: the layout and breadcrumbs, the load and error states, the bar, the shared editor, the Edit \| View switch, History, Skip's reason, Cancel, Refresh, the Process Changes confirmation, Edit Page Grouping and the exit. It has no mode or role branching, which `__tests__/edit-page.no-mode-branching.test.ts` pins. |
| The model           | [`edit-model.ts`](edit-model.ts)                       | The types: the document header, the notices, the bar, the editor, the board, Skip, Process Changes, Claim, the baseline, the failure surface and the navigation.                                                                                                                                                                              |
| The editor session  | [`use-editor-session.ts`](use-editor-session.ts)       | What the page and a model both need to know about the open editor: its controller, unsaved and saving state, the open section and its working copy, the view, and the running action (`run`).                                                                                                                                                 |
| The bar and reports | [`EditScreen.tsx`](EditScreen.tsx)                     | The bar's layout and labels, mapped onto the shared `ActionBar` (`../common/ActionBar.tsx`, also the document page's bar); the title (`../common/DocumentPageHeader.tsx`); the Processing Report and Summary dialogs (`../common/ReportModal.tsx`).                                                                                           |
| Unsaved edits       | [`use-discard-confirm.tsx`](use-discard-confirm.tsx)   | The "discard your unsaved changes?" question that Cancel (`use-edit-cancel.tsx`) and Refresh ask before losing edits.                                                                                                                                                                                                                         |
| The editor          | [`SectionEditor.tsx`](SectionEditor.tsx)               | The field editing and change tracking, the same in every mode.                                                                                                                                                                                                                                                                                |
| The board           | [`use-page-class-board.tsx`](use-page-class-board.tsx) | Edit Page Grouping as a dialog over the model's `EditBoard`, with the save error shown inside it.                                                                                                                                                                                                                                             |

## One adapter and one model per mode

Each mode is a three-line shell that creates the session and renders the page with its
model. The model hook holds every mode-specific decision; the adapter holds the server
calls.

| Mode             | Shell                    | Model                            | Adapter                                                                               |
| ---------------- | ------------------------ | -------------------------------- | ------------------------------------------------------------------------------------- |
| Direct edit      | `DocumentEdit.tsx`       | `direct-edit-model.tsx`          | `document-edit-adapter.ts`, `document-edit-save.ts`                                   |
| Production item  | `ProductionItemEdit.tsx` | `production-item-edit-model.tsx` | `production-item-edit-adapter.ts`                                                     |
| Case item        | `CaseItemEdit.tsx`       | `case-item-edit-model.tsx`       | `production-item-edit-adapter.ts`, without the document                               |
| Test Studio item | `TestSetItemEdit.tsx`    | `test-set-item-edit-model.tsx`   | `test-set-item-edit-adapter.ts`, with the editor slots in `test-set-editor-slots.tsx` |

A section result is read through `section-result.ts` (`fetchSectionResult`) in every mode.

A case item is a review item about a step of a workflow case, opened at
`/review-queues/cases/:key`. It has no document of its own, so its model shows the case,
and the content parts its workflow gave it (`../review-queues/ContentParts.tsx`) beside
the questionnaire, with no editor, and ends the review through the Production item's
operations and dialogs. The holder's edits of an editable draft part are autosaved with
the answers (`use-review-answers.ts`) and sent with Submit and Reject.

## Adding an action

1. Add the action to `EditAction` in `EditScreen.tsx`, and its button or menu item to the
   `ActionBar` controls `EditActions` builds there (the label stays in that file).
2. Add its show and disabled-reason fields to `EditBar` in `edit-model.ts`, and the handler
   to `EditReady` (a function that does the work and resolves the toast, or the exit).
3. Add the flow to `handleAction` in `EditPage.tsx`, as a branch before the Process
   Changes fallthrough: run it through `session.run`, so the
   bar is busy meanwhile and a failure is reported where the model's `failures.surface`
   says.
4. Fill the fields in each model where the action applies.
5. Add the control to `MUTATION_CONTROLS` in `scripts/tests/test_ux_story_relay.py` for
   every mutation it sends.

## Refresh

Refresh calls the model's `refresh`, the same read as the adapter's `reload` but one that
throws, so a failed read is reported through `failures` rather than replacing the page
with its load error. With unsaved edits it asks first (`useDiscardConfirm`), discards
them, re-reads, then bumps the editor's `reloadToken` so the open section is read again
and stays open.

## The board and the slots

`EditBoard` describes Edit Page Grouping for one mode: its pages (thumbnails signed only while
the board is open, or pages rendered from the source document), every section in board
terms, the class options, whether the class may change, the consequence text, an optional
check before opening, and `save`, which throws with the message shown inside the board.
The board opens from **Edit Page Grouping** on the Document Editor panel (SectionEditor's
`regroup` prop, which EditPage builds from the bar's `showRegroup` and
`regroupDisabledReason`), beside the panel's **Show Evaluation**, **Section** and **Show
Fields** controls; it is not in the bar's More Actions.

## Read-only, the version badge, field focus and Process Changes

- **Read-only.** A model sets `EditEditor.readOnlyReason` (and so `readOnly`) whenever
  the fields can't be edited. The page shows the reason as its first notice, with Claim
  when the bar offers it, or the model's `readOnlyAction` (Production: Take over). The
  Edit | View labels don't change.
- **The version badge.** `EditDocumentHeader.badge` is shown after the status. The Test
  Studio model sets it to `v{base} → v{draft}` while a draft version of the set is open,
  with the hover "Corrections go into version v{draft}; v{base} is preserved."
- **Field focus.** A review reason's chip, Next alert and a `?field=` link all go
  through the session's `focusField(sectionId, fieldPath)`, which issues a
  `FieldFocusRequest` (`field-focus.ts`); a new nonce repeats the same field.
  `SectionEditor` opens the section, expands the groups above the field, scrolls it into
  view and focuses its input.
- **Process Changes.** `EditProcess.confirm` (`EditProcessConfirm`) says what to ask
  first, after the open section's edits are saved. Omitted, it runs at once: a Test
  Studio item whose draft version is already open. Test Studio editing is draft-first:
  Save stores a draft and opens no version.

  | `confirm`                                           | Mode                                               | The dialog                                                                                                                                               |
  | --------------------------------------------------- | -------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `{ kind: 'reprocess' }`                             | Direct edit                                        | `ProcessChangesConfirmModal`, which reads the steps of the run for the document on the page (`getProcessChangesPlan`) and shows them with `PlannedSteps` |
  | `{ kind: 'version' }`                               | Test Studio item, no draft version of the set open | `ProcessChangesConfirmModal` with `variant="version"`                                                                                                    |
  | `{ kind: 'review-completion', objectKey, cycleId }` | Production item                                    | `ReviewCompletionModal` (`../review-queues/`)                                                                                                            |

## Finishing a review

A Production item's Process Changes opens `ReviewCompletionModal`, the dialog that
finishes a review. The reviewer chooses the ending, **Complete the review** or **Send
back for reprocessing**, and nothing else. The page holds no start step and offers
none: the server decides where the run starts, and
`../run-plan/__tests__/no-held-start-step.test.ts` pins that no component keeps one.

- **What the dialog shows.** One read, `getReviewCompletionPlan(objectKey, cycleId)`
  (`../run-plan/run-plan-api.ts`, through the `usePlannedRun` hook), answers both
  endings while the dialog is open. `PlannedSteps` (`../run-plan/PlannedSteps.tsx`)
  shows the ending chosen: the step the run starts at, every step with its state
  (Runs, Skipped, Not enabled) and the sections extracted again with their causes.
  The step labels are `stepMessageIn(stepId, mode)` of `StartStepPicker.tsx`, the
  UI's one set of step names.
- **A failed read does not block the review.** `PlannedSteps` shows a warning with
  Retry, and Complete review stays enabled.
- **What completing runs.** `EditProcess.run` completes the item
  (`completeReviewItem`). The server starts the run at Apply Review Changes, or at
  extraction for the sections the reviewer added or whose pages they changed, and
  applies the review after that extraction. The board's consequence text
  (`regroupConsequence` in `production-item-edit-model.tsx`) tells the reviewer so
  before they regroup.
- **Send back.** `EditSendBack.run(note?)` calls `sendBackItem(item, note)`, which
  sends no start step. The model offers it (`sendBack`) to whoever may finish the
  item; the dialog shows the option when the model does (`canSendBack`). A refusal
  is shown inside the dialog.
- **Blueprint mode.** `regroupDisabledReason` is `BDA_REGROUP_REASON`
  (`document-edit-status.ts`) for an item whose `processingMode` is `bda`: a BDA run
  cannot extract a section again, and the server refuses the regroup.
- **Reports.** `EditDocumentHeader.ruleValidation` (`reportUri`, or
  `unavailableReason`) gives the bar its Policy Rule Validation Summary item, in the
  direct edit and the Production item; `EditScreen` opens it in `DocumentReportDialog`.

## History and saving field edits

- **History.** `EditReady.history` (`EditHistory`) says what Reports › History shows.
  The direct edit and the Production item give `{ objectKey }`, and
  `EditorHistoryModal` shows the document's History report
  (`../document-history/DocumentHistoryReport.tsx`), read from the server with
  `listDocumentHistory`: **Timeline**, **Field Edits** (every section) and **Review
  Results**, each tab read a page at a time with Load more. The Document Details page
  opens the same report from its Reports menu, for every role. The Test Studio item
  gives the open label's field edits and review activity instead, and the dialog shows
  **Field Edits** and **Review Activity** from them.
- **The direct save.** A direct edit's Save goes through `document-edit-save.ts`. An
  Admin or Author saves with `saveDocumentSectionEdits`, sending the edited section
  and `baseHash`, the sha256 of the section result's text as it was loaded or last
  saved. The server refuses a stale base (`STALE_EDIT`), a document in a review queue
  (`QUEUE_MANAGED`) and a document still processing; it builds the section's
  `_editHistory`, writes the baseline at the same key when it changed, records the
  edit in the document's history, and returns the saved text and its hash for the
  next save. A reviewer-only caller saves the prediction with `saveSectionReviewEdits`
  and no baseline. A Test Studio run's document (`isTestRunDocument`) offers no
  baseline editing, because its baseline is the test set's ground truth and the
  server refuses a save that carries one. For a caller who is not an Admin it opens
  read-only, because the server refuses that caller any save to it: completing its
  section review writes the edited section into the test set's ground truth.
- **Reload.** A Production item is read again every 60 seconds
  (`REVIEW_ITEM_POLL_INTERVAL_MS`, `production-item-edit-adapter.ts`); a draft is
  saved as the reviewer types.

## List items and missing fields (Test Studio)

`EditEditor.structureEdits` (SectionEditor's `structureEdits`) turns on **Add item**,
the per-item remove button and **Add field** in the Visual Editor. Only the Test Studio
model sets it: annotation builds ground truth, while a Production review and the direct
edit correct the values a run extracted, so their editors keep only the value controls
(and the JSON Editor tab). `document-edit.test.tsx` and `production-item-edit.test.tsx`
pin that they do not set it.

- **The schema.** The editor finds the open section's class in `mergedConfig`
  (`findClassSchema` in
  [`../common/structure-edits.ts`](../common/structure-edits.ts), which the field
  renderer also imports) and hands the field renderer a `StructureEditing`: the schema
  and the four operations. The renderer asks `listEditing`, `missingFields` and
  `nullFillKind` what to offer at each path and calls the operations; the editor
  applies them to the working copy with the pure functions of the same file. Where the
  schema does not describe a list's items or an object's fields, nothing is offered
  there. A `$ref` the class's own `$defs` does not define is one such place, and the
  editor names it in a warning (`unresolvedRefs` in `utils/idpSchemaExtensions.ts`,
  which the schema editor's save check also uses). The controls are hidden read-only, under a Show Fields filter, while
  comparing with a baseline and while real values are shown.
- **Explainability follows the row.** `removeListItem` removes the item's entry from
  `explainability_info` too, which is positional; an added item has no entry, and
  `addField` and `fillNull` remove any entry at the path they fill.
- **Types.** The input of an empty field stores text, so before saving
  `coerceFilledValues` turns text into a number or boolean where the schema types the
  field so and the text reads as one, but only in values the controls created and in
  fields that were empty when loaded. The editor keeps the created paths in a ref,
  moved up by `shiftCreated` as items above them are removed, and the removals
  themselves, re-based by `shiftRemovals` when an item of an outer list goes, so a
  value is compared with where its row was when loaded (`loadedIndexOf`, which the
  edited-field set the renderer gets uses too, so rows that moved up are not shown as
  edits); it clears both on load, discard, save and any change made in the JSON Editor
  tab. A structure edit also sets Show Fields back to all fields: the controls are
  offered under a filter only on a section with no fields, and the first value added
  would otherwise hide them.
- **Notes.** While a Show Fields filter hides the controls, or the section's class
  schema cannot be read (the labelling profile is loading, out of the user's
  `allowedConfigVersions`, or lacks the class), a line in the Visual Editor says so.
- **The save check.** Before `onSave`, `introducedViolations` compares the working copy
  with the section as loaded and refuses the save (the editor's error alert, nothing
  sent) when the edits introduced a `minItems`, `maxItems` or `required` violation,
  counted per path with list indices dropped so a removed row does not move an existing
  violation into a "new" one. The server does not check labels against the schema; the
  resolvers store the section as sent, as before.

## Questionnaires and what a queue shows

A Production item's queue can have a questionnaire and can show less than the editor
(its `extractedData` and `documentPages` settings). The model takes all of it from
`production-item-questionnaire.tsx` (`productionQuestionnaireView`): View only keeps the
editor read-only with no Save and no regrouping, Hidden puts the document in the
editor's place (`EditReady.content`), and Not shown leaves the work area to the panel.
The panel, earlier results and a submitted item's result go in `EditReady.aside`, which
`EditScreen` lays out beside the editor. The finishing button's label is
`EditBar.primaryLabel` (Submit), and `EditProcess.precheck` holds it, naming the
required questions unanswered, before anything is saved or asked. The answers live in
`use-review-answers.ts`: cleared when a Show when hides their question, autosaved with
`saveReviewAnswers` and the revision they were edited from, and flushed before Release,
Reject and Submit. A flush that finds newer answers (`STALE_ANSWERS`) stops Submit and
Reject, so nothing the person has not seen is sent, and a failed one stops Release. The
panel is disabled while an action runs, and once the review has ended (`settled`)
nothing more is saved. Answers and channel are sent only for an item with a
questionnaire, and the queue dialog sends the questionnaire settings only when they
changed, so an API from before questionnaires, which refuses arguments it does not know,
keeps working. The panel, the editor of a queue's questions and
the rules both apply (`visibleKeys`, `unansweredRequired`, `keyFromLabel`) are in
`../questionnaire/`.

## The breadcrumbs

`EditNavigation.trail` is the whole breadcrumb trail. Each mode builds it with
`editTrail` (`review-queues/breadcrumbs.ts`) from where the page was opened — the
`?from=` the link carries (`EditOrigin`: `document`, `review`, `queues`, `tasks`,
`test-studio`, `inbox`) — and, without one, from the role: Review Management for an
Admin's queue or test set item, Tasks for an Annotator, Test Studio for an Author's test
set item, and the document page for a direct edit. The queue or test set is named only
once it has loaded, never by its id first.

The Test Studio model takes its editor content from `useTestSetEditorSlots`: the
baselines as sections, the page images, the class config the labels were written under,
the board over the set's 0-based page indices, and the slots the editor renders (the
pages-moved warning, the Re-extract notice and the pages field, the no-fields text, the
page-image notices).
