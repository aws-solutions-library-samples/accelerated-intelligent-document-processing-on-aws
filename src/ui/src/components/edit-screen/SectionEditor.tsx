// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * SectionEditor — the edit page's Document Editor panel, the same in every mode.
 *
 * A Section dropdown at its top left (for more than one section); page images on the
 * left and, on the right, tabs with a visual form over the section result's
 * `inference_result` and a raw JSON editor. The field edits are under the page's
 * History, and its Save and Cancel are in the page's bar (through `controllerRef`).
 *
 * The editor owns the field editing and change tracking. How a section is loaded and
 * saved, and anything mode-specific (a Test Studio item's notices, Re-extract and
 * pages field, from test-set-editor-slots.tsx), comes in through props and slots, so
 * there is one editor rather than one per mode.
 */

import React, { useState, useEffect, useMemo, useRef } from 'react';
import {
  Alert,
  Box,
  Button,
  ButtonDropdown,
  Container,
  CopyToClipboard,
  FormField,
  Header,
  SpaceBetween,
  Spinner,
  Tabs,
  Toggle,
} from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageTag,
  type NoMessageValues,
  type TypedMessageDescriptor,
} from 'react-intl';
import useUnsavedChangesGuard from '../../hooks/use-unsaved-changes-guard';
import PageImageViewer from '../common/PageImageViewer';
import FormFieldRenderer from '../document-viewer/FormFieldRenderer';
import { useProtectedValues } from './protected-values';
import JSONEditorTab from '../document-viewer/JSONEditorTab';
import { valueSourceLabel } from '../common/labels';
import { SectionClassEvaluation } from '../common/ClassMismatchIndicator';
import { diffLeafPaths } from './document-edit-save';
import {
  addField,
  addListItem,
  coerceFilledValues,
  fillNull,
  findClassSchema,
  introducedViolations,
  removeListItem,
  shiftCreated,
  shiftRemovals,
  loadedIndexOf,
  type ListRemoval,
  type StructureEditing,
  type ValuePath,
  type StructureViolation,
} from '../common/structure-edits';
import { unresolvedRefs } from '../../utils/idpSchemaExtensions';
import { collapseKeysAbove, DOCUMENT_DATA_ROOT_KEY, focusFieldNode } from './field-focus';
import type { FieldFocusRequest } from './field-focus';
import type { LoadedSection, ReviewPage, ReviewSectionRef } from './types';
import type { SectionEvaluation } from './use-section-evaluation';
import { editPageErrorText, editScreenSharedMessages } from './edit-messages';

const logger = new ConsoleLogger('SectionEditor');

type ErrorText = { readonly error: string };
type Bold = { readonly b: MessageTag };

const messages = defineMessages<{
  sectionTab: { readonly sectionId: string; readonly documentClass: string };
  sectionTabNoClass: { readonly sectionId: string };
  loadFailed: ErrorText;
  saveFailed: ErrorText;
  unsavedChanges: NoMessageValues;
  switchDiscardConfirm: NoMessageValues;
  showEvaluation: NoMessageValues;
  sectionAriaLabel: { readonly section: string };
  sectionFallback: NoMessageValues;
  filterAriaLabel: { readonly filter: string };
  filterAll: NoMessageValues;
  filterAlerts: NoMessageValues;
  filterEvalMismatches: NoMessageValues;
  filterNeedsEvaluation: NoMessageValues;
  editPageGrouping: NoMessageValues;
  noGeometry: NoMessageValues;
  renderingPages: NoMessageValues;
  loadingSection: NoMessageValues;
  tabVisual: NoMessageValues;
  tabJson: NoMessageValues;
  comparisonHeader: NoMessageValues;
  comparisonBody: NoMessageValues;
  baselineHint: Bold;
  fieldLinkLabel: NoMessageValues;
  fieldLinkDescription: Bold & { readonly path: string };
  fieldLinkCopy: NoMessageValues;
  fieldLinkCopied: NoMessageValues;
  fieldLinkCopyFailed: NoMessageValues;
  noValuesHeader: NoMessageValues;
  noValuesEmpty: NoMessageValues;
  noValuesMissing: NoMessageValues;
  structureInvalid: { readonly documentClass: string; readonly problems: string };
  problemMinItems: { readonly path: string; readonly limit: number };
  problemMaxItems: { readonly path: string; readonly limit: number };
  problemRequired: { readonly path: string; readonly field: string };
  problemRequiredRoot: { readonly field: string };
  problemsMore: { readonly count: number };
  structureFiltered: NoMessageValues;
  structureNoSchema: { readonly documentClass: string };
  structureUnresolvedRefs: { readonly documentClass: string; readonly refs: string };
}>({
  sectionTab: {
    id: 'editScreen.sectionEditor.sectionTab',
    defaultMessage: 'Section {sectionId} ({documentClass})',
    description:
      "A section's name in the Section menu of the edit page's section editor, and on the menu's button. {sectionId} is the section's id and {documentClass} its document class, as the document holds them.",
  },
  sectionTabNoClass: {
    id: 'editScreen.sectionEditor.sectionTabNoClass',
    defaultMessage: 'Section {sectionId} (no class)',
    description:
      "A section's name in the Section menu of the edit page's section editor, and on the menu's button, for a section with no document class. {sectionId} is the section's id.",
  },
  loadFailed: {
    id: 'editScreen.sectionEditor.loadFailed',
    defaultMessage: 'Failed to load ground truth: {error}',
    description:
      "Error in the edit page's section editor when the open section's results could not be read. {error} is why: the server's error text, shown as is, or, for an error the edit page raises itself, that error's own message in the user's language.",
  },
  saveFailed: {
    id: 'editScreen.sectionEditor.saveFailed',
    defaultMessage: 'Failed to save: {error}',
    description:
      "Error in the edit page's section editor when the open section could not be saved. {error} is why: the server's error text, shown as is, or, for an error the edit page raises itself, that error's own message in the user's language.",
  },
  unsavedChanges: {
    id: 'editScreen.sectionEditor.unsavedChanges',
    defaultMessage: 'You have unsaved changes. Leave this document and discard them?',
    description:
      'Confirmation the browser shows when the user follows a link in the app away from the edit page with unsaved edits in its section editor.',
  },
  switchDiscardConfirm: {
    id: 'editScreen.sectionEditor.switchDiscardConfirm',
    defaultMessage: 'You have unsaved ground truth changes. Discard them and switch sections?',
    description:
      "Confirmation the browser shows when the user picks another section in the Section menu of the edit page's section editor with unsaved edits.",
  },
  showEvaluation: {
    id: 'editScreen.sectionEditor.showEvaluation',
    defaultMessage: 'Show Evaluation',
    description:
      "Toggle in the header of the edit page's section editor that compares every field with the document's evaluation baseline.",
  },
  sectionAriaLabel: {
    id: 'editScreen.sectionEditor.sectionAriaLabel',
    defaultMessage: 'Section: {section}',
    description:
      "Screen-reader name of the Section menu in the header of the edit page's section editor. {section} is the open section's name, as the menu shows it.",
  },
  sectionFallback: {
    id: 'editScreen.sectionEditor.sectionFallback',
    defaultMessage: 'Section',
    description: "Text of the Section menu's button in the header of the edit page's section editor when the document lists no section.",
  },
  filterAriaLabel: {
    id: 'editScreen.sectionEditor.filterAriaLabel',
    defaultMessage: 'Show fields: {filter}',
    description:
      "Screen-reader name of the menu in the header of the edit page's section editor that chooses which fields the Visual Editor tab shows. {filter} is the current choice, as the menu shows it.",
  },
  filterAll: {
    id: 'editScreen.sectionEditor.filter.all',
    defaultMessage: 'All fields',
    description:
      "Choice of the menu in the header of the edit page's section editor that chooses which fields the Visual Editor tab shows: every field.",
  },
  filterAlerts: {
    id: 'editScreen.sectionEditor.filter.alerts',
    defaultMessage: 'Confidence alerts only',
    description:
      "Choice of the menu in the header of the edit page's section editor that chooses which fields the Visual Editor tab shows: the fields whose confidence is below their threshold.",
  },
  filterEvalMismatches: {
    id: 'editScreen.sectionEditor.filter.evalMismatches',
    defaultMessage: 'Evaluation mismatches only',
    description:
      "Choice of the menu in the header of the edit page's section editor that chooses which fields the Visual Editor tab shows: the fields that differ from the evaluation baseline.",
  },
  filterNeedsEvaluation: {
    id: 'editScreen.sectionEditor.filterNeedsEvaluation',
    defaultMessage: 'Turn on Show Evaluation first',
    description:
      "Why the Evaluation mismatches only choice of the edit page's section editor is unavailable. Show Evaluation is the toggle beside the menu.",
  },
  editPageGrouping: {
    id: 'editScreen.sectionEditor.editPageGrouping',
    defaultMessage: 'Edit Page Grouping',
    description:
      "Button in the header of the edit page's section editor that opens the Edit Page Grouping dialog, which groups the document's pages into sections.",
  },
  noGeometry: {
    id: 'editScreen.sectionEditor.noGeometry',
    defaultMessage: 'No field geometry available for this baseline — bounding-box highlighting is disabled.',
    description:
      "Note under the page images of the edit page's section editor when the open section's results hold no explainability_info, so no field can be highlighted on the page images.",
  },
  renderingPages: {
    id: 'editScreen.sectionEditor.renderingPages',
    defaultMessage: 'Rendering document pages…',
    description: "Shown beside a spinner in the edit page's section editor while the document's page images load.",
  },
  loadingSection: {
    id: 'editScreen.sectionEditor.loadingSection',
    defaultMessage: 'Loading the section…',
    description: "Shown beside a spinner in the edit page's section editor while the open section's results are read.",
  },
  tabVisual: {
    id: 'editScreen.sectionEditor.tab.visual',
    defaultMessage: 'Visual Editor',
    description: "Tab of the edit page's section editor that shows the open section's fields as a form.",
  },
  tabJson: {
    id: 'editScreen.sectionEditor.tab.json',
    defaultMessage: 'JSON Editor',
    description: "Tab of the edit page's section editor that shows the open section's results as raw JSON.",
  },
  comparisonHeader: {
    id: 'editScreen.sectionEditor.comparison.header',
    defaultMessage: 'Evaluation Comparison Mode',
    description: "Heading of the note in the Visual Editor tab of the edit page's section editor while Show Evaluation is on.",
  },
  comparisonBody: {
    id: 'editScreen.sectionEditor.comparison.body',
    defaultMessage:
      'Showing predicted values with evaluation baseline. Fields with mismatches are highlighted with evaluation scores and reasons.',
    description: "Text of the note in the Visual Editor tab of the edit page's section editor while Show Evaluation is on.",
  },
  baselineHint: {
    id: 'editScreen.sectionEditor.baselineHint',
    defaultMessage:
      'This document has an evaluation baseline. Turn on <b>Show Evaluation</b> to compare every field against it, not just the class.',
    description:
      "Hint in the Visual Editor tab of the edit page's section editor while Show Evaluation is off and the document has an evaluation baseline. <b>Show Evaluation</b> names the toggle in the editor's header.",
  },
  fieldLinkLabel: {
    id: 'editScreen.sectionEditor.fieldLink.label',
    defaultMessage: 'Ask someone about this field',
    description:
      "Label above the button in the Visual Editor tab of the edit page's section editor that copies a link to the selected field.",
  },
  fieldLinkDescription: {
    id: 'editScreen.sectionEditor.fieldLink.description',
    defaultMessage:
      'Copies a link that opens this document with <b>{path}</b> selected. Share it when you need a second opinion on a value.',
    description:
      "Text under Ask someone about this field in the Visual Editor tab of the edit page's section editor. {path} is the selected field's path in the document's results (such as LineItems[0].Rate), shown as is.",
  },
  fieldLinkCopy: {
    id: 'editScreen.sectionEditor.fieldLink.copy',
    defaultMessage: 'Copy link to field',
    description: "Button in the Visual Editor tab of the edit page's section editor that copies a link to the selected field.",
  },
  fieldLinkCopied: {
    id: 'editScreen.sectionEditor.fieldLink.copied',
    defaultMessage: 'Field link copied',
    description: "Shown after Copy link to field, in the edit page's section editor, copied the link.",
  },
  fieldLinkCopyFailed: {
    id: 'editScreen.sectionEditor.fieldLink.copyFailed',
    defaultMessage: 'Could not copy the field link',
    description: "Shown after Copy link to field, in the edit page's section editor, could not copy the link.",
  },
  noValuesHeader: {
    id: 'editScreen.sectionEditor.noValues.header',
    defaultMessage: 'No field values for this section',
    description:
      "Heading of the note in the Visual Editor tab of the edit page's section editor when the open section's results hold no field.",
  },
  noValuesEmpty: {
    id: 'editScreen.sectionEditor.noValues.empty',
    defaultMessage: 'This section has an empty result: extraction ran but produced no fields.',
    description: "Text of the note in the edit page's section editor when the open section's results hold an empty inference_result.",
  },
  noValuesMissing: {
    id: 'editScreen.sectionEditor.noValues.missing',
    defaultMessage: 'This section has no inference_result at all.',
    description:
      "Text of the note in the edit page's section editor when the open section's results hold no inference_result. inference_result is the results' JSON key, kept as is.",
  },
  structureInvalid: {
    id: 'editScreen.sectionEditor.structureInvalid',
    defaultMessage: 'Not saved: these labels no longer fit the {documentClass} schema: {problems}. Undo those changes, then save again.',
    description:
      "Error in the ground-truth editor of a Test Studio document when Save or Process Changes is refused because the edits (usually made in the JSON Editor tab) break the class schema's list sizes or required fields. {documentClass} is the section's document class; {problems} is a list of the problems, each one of the problem messages, already joined.",
  },
  problemMinItems: {
    id: 'editScreen.sectionEditor.problem.minItems',
    defaultMessage: '{path} needs at least {limit, plural, one {# item} other {# items}}',
    description:
      "One problem in the list of the structureInvalid error of the ground-truth editor: a list holds fewer items than its schema's minItems. {path} is the list's path in the results (such as LineItems), shown as is; {limit} is the minimum.",
  },
  problemMaxItems: {
    id: 'editScreen.sectionEditor.problem.maxItems',
    defaultMessage: '{path} can hold at most {limit, plural, one {# item} other {# items}}',
    description:
      "One problem in the list of the structureInvalid error of the ground-truth editor: a list holds more items than its schema's maxItems. {path} is the list's path in the results (such as LineItems), shown as is; {limit} is the maximum.",
  },
  problemRequired: {
    id: 'editScreen.sectionEditor.problem.required',
    defaultMessage: '{path} is missing the required field {field}',
    description:
      "One problem in the list of the structureInvalid error of the ground-truth editor: a group of fields lacks a field its schema requires. {path} is the group's path in the results (such as LineItems[0]) and {field} the missing field's name, both shown as is.",
  },
  problemRequiredRoot: {
    id: 'editScreen.sectionEditor.problem.requiredRoot',
    defaultMessage: 'the section is missing the required field {field}',
    description:
      "One problem in the list of the structureInvalid error of the ground-truth editor: the section's own fields lack one the schema requires. {field} is the missing field's name, shown as is. Starts lower-case because it follows other problems in a list.",
  },
  problemsMore: {
    id: 'editScreen.sectionEditor.problem.more',
    defaultMessage: '{count, plural, one {# more problem} other {# more problems}}',
    description:
      'Last item of the list of problems in the structureInvalid error of the ground-truth editor, when the list names only the first few: how many more there are. {count} is that number. Starts lower-case because it follows other problems in a list.',
  },
  structureFiltered: {
    id: 'editScreen.sectionEditor.structureFiltered',
    defaultMessage: 'Add item, the remove buttons and Add field are shown when Show Fields is set to All fields.',
    description:
      'Note in the Visual Editor tab of the ground-truth editor of a Test Studio document while the Show Fields menu hides some fields. Add item, Add field and All fields name controls of the editor, and Show Fields the menu.',
  },
  structureNoSchema: {
    id: 'editScreen.sectionEditor.structureNoSchema',
    defaultMessage:
      'Add item, the remove buttons and Add field need the {documentClass} schema, which is not available here: the configuration these labels were written under is still loading, is not one you may read, or does not define this class in a form these controls can read.',
    description:
      "Note in the Visual Editor tab of the ground-truth editor of a Test Studio document when the section's class schema cannot be read, so the controls that add and remove list items and fields are not offered. {documentClass} is the section's document class, as the document holds it.",
  },
  structureUnresolvedRefs: {
    id: 'editScreen.sectionEditor.structureUnresolvedRefs',
    defaultMessage:
      'The {documentClass} schema refers to {refs}, which it does not define, so the fields there offer no Add item or Add field and Save does not check them. An Admin can correct the class in the configuration.',
    description:
      "Warning in the Visual Editor tab of the ground-truth editor of a Test Studio document when the section's class schema uses JSON Schema references ($ref) that point at no definition of the class. {documentClass} is the section's document class; {refs} is a comma-separated list of the references, such as #/$defs/Address. Add item and Add field name controls of the editor.",
  },
});

/** How many schema problems a refused save names before summing up the rest. */
const MAX_PROBLEMS_SHOWN = 5;

/** One schema problem, worded. */
const problemText = (v: StructureViolation, intl: IntlShape): string => {
  if (v.kind === 'minItems') return intl.formatMessage(messages.problemMinItems, { path: v.path, limit: v.limit ?? 0 });
  if (v.kind === 'maxItems') return intl.formatMessage(messages.problemMaxItems, { path: v.path, limit: v.limit ?? 0 });
  return v.path
    ? intl.formatMessage(messages.problemRequired, { path: v.path, field: v.field ?? '' })
    : intl.formatMessage(messages.problemRequiredRoot, { field: v.field ?? '' });
};

/** Renders a `<b>...</b>` element value. */
const bold = (chunks: React.ReactNode[]): React.JSX.Element => <b>{chunks}</b>;

/** What the slots see of the editor's state for the open section. */
export interface SectionEditorContext {
  /** The open section's working copy, or null while nothing is loaded. */
  data: Record<string, unknown> | null;
  /** Replace the working copy (for example, to change the document class). */
  setData: (data: Record<string, unknown>) => void;
  selectedSectionId: string;
  hasChanges: boolean;
  /** Add item, remove and Add field are offered for the open section. */
  structureEditable: boolean;
}

type Slot = (ctx: SectionEditorContext) => React.ReactNode;

/**
 * What a parent that places the Save and Discard actions itself (the unified editor's
 * top bar) calls. `save` saves the open section when it has changes and resolves true
 * when there was nothing to save or the save succeeded.
 */
export interface SectionEditorController {
  save: () => Promise<boolean>;
  discard: () => void;
  isDirty: () => boolean;
}

export interface SectionEditorProps {
  objectKey: string;
  sections: ReviewSectionRef[];
  pages: ReviewPage[];
  isReadOnly: boolean;
  /** Fetch one section's result. */
  loadSection: (sectionId: string) => Promise<LoadedSection>;
  /**
   * Persist one section. May return the object actually stored (for example, with
   * provenance the adapter added), which becomes the new unchanged state.
   */
  onSave: (sectionId: string, data: Record<string, unknown>) => Promise<void | Record<string, unknown>>;
  /** Called after a successful save. */
  onSaved?: (sectionId: string) => void;
  /** Called after each successful load, with the parsed result. */
  onLoaded?: (sectionId: string, data: Record<string, unknown>) => void;
  /** Called whenever the working copy changes, so an adapter can derive state from it. */
  onDataChange?: (data: Record<string, unknown> | null) => void;
  onDirtyChange?: (dirty: boolean) => void;
  /**
   * Edit Page Grouping, the last of the widget's buttons: opens the page-grouping board.
   * Omitted where the mode offers no regrouping.
   */
  regroup?: { disabledReason?: string; loading?: boolean; onClick: () => void };
  /** Canonical path of a field to select on open ("LineItems[0].Rate"): the first focus request. */
  focusFieldPath?: string | null;
  /** Move to a field: open its section, expand the groups above it, scroll to it and focus it. */
  focusRequest?: FieldFocusRequest | null;
  /** Builds a shareable link to one field; omitted hides the affordance. */
  buildFieldLink?: ((fieldPath: string) => string) | null;
  /** Bumped by the adapter to re-read the open section (its key is unchanged). */
  reloadToken?: number;
  /** Under the section dropdown: notices about the document's sections. */
  headerExtras?: Slot;
  /** At the top of the visual tab: the class control and section facts. */
  classSlot?: Slot;
  /** What to say when the open section has no field values. */
  emptyFieldsSlot?: Slot;
  /** Above the page images: loading and availability notices. */
  pagesNotice?: React.ReactNode;
  pagesLoading?: boolean;
  /** Save automatically this long after the last edit (live drafts). */
  autosaveMs?: number;
  /** Ask before switching sections with unsaved changes (off when autosaving). */
  confirmSectionSwitch?: boolean;
  unsavedChangesMessage?: string;
  /** Filled with the editor's save, discard and dirty check, for the page's bar. */
  controllerRef?: React.MutableRefObject<SectionEditorController | null>;
  onSavingChange?: (saving: boolean) => void;
  onSelectedSectionChange?: (sectionId: string | null) => void;
  /** The document's configuration, for the field renderer's per-field thresholds. */
  mergedConfig?: Record<string, unknown>;
  /** The evaluation baseline to compare with and edit (direct edit). */
  evaluation?: SectionEvaluation;
  /** The section to open first; defaults to the first section. */
  initialSectionId?: string | null;
  /**
   * Shown in place of the panes (the source document). The editor stays
   * mounted meanwhile, so switching back keeps the unsaved edits.
   */
  body?: React.ReactNode;
  /** The "Fields to show" choice to open with: a queue item with review reasons opens on its alerts. */
  defaultFilter?: 'none' | 'confidence-alerts';
  /**
   * Offer Add item, remove item and Add field from the section's class schema (in
   * `mergedConfig`), and refuse a save that breaks the schema's list sizes or required
   * fields. Test Studio annotation only.
   */
  structureEdits?: boolean;
}

/** Which fields the Visual Editor tab shows: the values the field renderer filters by. */
type FilterValue = 'none' | 'confidence-alerts' | 'eval-mismatches';
const filterMessages: Record<FilterValue, TypedMessageDescriptor<NoMessageValues>> = {
  none: messages.filterAll,
  'confidence-alerts': messages.filterAlerts,
  'eval-mismatches': messages.filterEvalMismatches,
};
/** The widget's panes fill the viewport below the screen's header, but never shrink below a usable height. */
const WIDGET_PANE_HEIGHT = 'max(480px, calc(100vh - 260px))';

/**
 * A section tab's label, naming the class — or naming its absence.
 *
 * An unclassified section used to read as a bare `Section 1` beside a classified
 * `Section 2 (Invoice)`, so the missing class was expressed only as *absent*
 * parenthetical text. That reads as "this tab just shows the number", not "this section
 * has no class" — and it is the reason the section has no extracted fields, so it is
 * worth saying out loud.
 */
const sectionTabLabel = (sectionId: string, documentClass: string | null | undefined, intl: IntlShape): string =>
  documentClass
    ? intl.formatMessage(messages.sectionTab, { sectionId, documentClass })
    : intl.formatMessage(messages.sectionTabNoClass, { sectionId });

const SectionEditor = ({
  objectKey,
  sections,
  pages,
  isReadOnly,
  loadSection,
  onSave,
  onSaved,
  onLoaded,
  onDataChange,
  onDirtyChange,
  focusFieldPath = null,
  focusRequest = null,
  buildFieldLink = null,
  reloadToken = 0,
  headerExtras,
  classSlot,
  emptyFieldsSlot,
  pagesNotice,
  pagesLoading = false,
  autosaveMs,
  confirmSectionSwitch = true,
  unsavedChangesMessage,
  controllerRef,
  onSavingChange,
  onSelectedSectionChange,
  mergedConfig,
  evaluation,
  initialSectionId = null,
  body,
  regroup,
  defaultFilter = 'none',
  structureEdits = false,
}: SectionEditorProps): React.JSX.Element => {
  const intl = useIntl();
  const firstSectionId = (): string =>
    (initialSectionId && sections.some((s) => s.sectionId === initialSectionId) ? initialSectionId : sections[0]?.sectionId) ?? '1';
  const [selectedSectionId, setSelectedSectionId] = useState<string>(firstSectionId);
  const [localData, setLocalData] = useState<Record<string, unknown> | null>(null);
  const [originalJson, setOriginalJson] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  // Held as the message and the error, and worded where it shows.
  const [error, setError] = useState<{ message: TypedMessageDescriptor<ErrorText>; cause: unknown } | null>(null);
  // Why the last save was refused for breaking the class schema, worded.
  const [structureError, setStructureError] = useState<string | null>(null);
  const [activeFieldGeometry, setActiveFieldGeometry] = useState<Record<string, unknown> | null>(null);
  // Canonical path of the field the reviewer last clicked, so it can be linked.
  const [selectedFieldPath, setSelectedFieldPath] = useState<string | null>(null);
  const [collapsedPaths, setCollapsedPaths] = useState<Set<string>>(new Set());
  const [filterMode, setFilterMode] = useState<FilterValue>(defaultFilter);
  const [activeTabId, setActiveTabId] = useState('visual');
  const [showEvaluation, setShowEvaluation] = useState(false);
  // Latest callbacks, so the load effect does not re-run when a parent re-renders.
  const loadRef = useRef(loadSection);
  loadRef.current = loadSection;
  const onLoadedRef = useRef(onLoaded);
  onLoadedRef.current = onLoaded;

  const selectedSection = sections.find((s) => s.sectionId === selectedSectionId) ?? sections[0];

  // Reset to the first section when switching documents.
  useEffect(() => {
    setSelectedSectionId(firstSectionId());
  }, [objectKey, sections]);

  useEffect(() => {
    if (onSelectedSectionChange) onSelectedSectionChange(selectedSection?.sectionId ?? null);
  }, [selectedSection?.sectionId]);

  useEffect(() => {
    if (!selectedSection) {
      setLocalData(null);
      setOriginalJson(null);
      return undefined;
    }
    let cancelled = false;
    const load = async () => {
      setIsLoading(true);
      setError(null);
      setStructureError(null);
      createdPaths.current = [];
      removals.current = [];
      setActiveFieldGeometry(null);
      try {
        const loaded = await loadRef.current(selectedSection.sectionId);
        if (cancelled) return;
        const parsed = loaded.data as Record<string, unknown>;
        setLocalData(parsed);
        setOriginalJson(loaded.raw);
        if (onLoadedRef.current) onLoadedRef.current(selectedSection.sectionId, parsed);
      } catch (err) {
        logger.error('Error loading section:', err);
        if (!cancelled) setError({ message: messages.loadFailed, cause: err });
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };
    load();
    return () => {
      cancelled = true;
    };
  }, [selectedSection?.sectionId, selectedSection?.resultUri, selectedSection?.draftUri, reloadToken]);

  useEffect(() => {
    if (onDataChange) onDataChange(localData);
  }, [localData]);

  const hasChanges = useMemo(() => {
    if (!localData || originalJson === null) return false;
    try {
      return JSON.stringify(localData) !== JSON.stringify(JSON.parse(originalJson));
    } catch {
      return true;
    }
  }, [localData, originalJson]);

  // What Add item, Add field and the null fill made, and the items removed, since the
  // section was loaded or saved (Test Studio's structure controls; see structureEditing).
  const createdPaths = useRef<ValuePath[]>([]);
  const removals = useRef<ListRemoval[]>([]);

  // Leaf paths whose value differs from what was loaded. The renderer uses this to
  // relabel the field as the reviewer's own and to drop the model's confidence,
  // which otherwise stayed attached to hand-typed text.
  const predictionChanges = useMemo(() => {
    // A Set, not a Map: only membership is consulted, and the renderer's prop is
    // a set of edited paths.
    const changes = new Set<string>();
    if (!localData || originalJson === null) return changes;
    let original: Record<string, unknown>;
    try {
      original = JSON.parse(originalJson) as Record<string, unknown>;
    } catch {
      return changes;
    }
    const walk = (now: unknown, before: unknown, trail: string[], at: ValuePath) => {
      if (now !== null && typeof now === 'object') {
        const beforeObj = (before ?? {}) as Record<string, unknown>;
        if (Array.isArray(now)) {
          // Compared with where each item was when loaded: after a removal the items
          // below it moved up, and are not edits.
          // Indices ARE kept: an edit to LineItems[3].Rate must mark that row and
          // no other. Dropping them produced the key LineItems.Rate, which every
          // row computes too, so a single corrected cell relabelled the entire
          // column "Your value:" and suppressed the model's confidence on values
          // the reviewer never touched. The renderer looks these up with a
          // matching index-preserving key (editedFieldPaths).
          now.forEach((item, i) =>
            walk(
              item,
              Array.isArray(before) ? before[loadedIndexOf(removals.current, at, i)] : undefined,
              [...trail, String(i)],
              [...at, i],
            ),
          );
        } else {
          Object.entries(now as Record<string, unknown>).forEach(([k, v]) => walk(v, beforeObj[k], [...trail, k], [...at, k]));
        }
        return;
      }
      if (now !== before) changes.add(trail.join('.'));
    };
    walk(localData.inference_result ?? {}, original.inference_result ?? {}, [], []);
    return changes;
  }, [localData, originalJson]);

  // Test-set values carry a label source and are ground truth, not predictions.
  const labelSource = localData?.labelSource;
  const valueLabels = useMemo(() => valueSourceLabel(intl, typeof labelSource === 'string' ? labelSource : null), [intl, labelSource]);
  const explainabilityInfo = (localData?.explainability_info as Record<string, unknown> | Record<string, unknown>[] | null) ?? null;
  const inferenceResult =
    (localData?.inference_result as Record<string, unknown> | undefined) ??
    (localData?.inferenceResult as Record<string, unknown> | undefined) ??
    null;
  /**
   * Whether there is anything to render, as opposed to an object being present.
   *
   * `{}` is truthy, so an empty result took the render path and produced a "Document
   * Data" heading with no children and no explanation — visually identical to the
   * renderer having failed.
   */
  const hasFieldValues = Boolean(inferenceResult && Object.keys(inferenceResult).length > 0);

  // Packet-splitting results carry the section's document-absolute page indices
  // (0-based). Use them to restrict the image pane to this section's pages; else the
  // adapter's page ids for the section; otherwise show the whole document.
  const splitPageIndices = (localData?.split_document as Record<string, unknown> | undefined)?.page_indices as number[] | undefined;
  const sectionPageIds = selectedSection?.pageIds;
  const sectionPages = useMemo(() => {
    if (pages.length === 0) return pages;
    if (splitPageIndices?.length) return splitPageIndices.map((idx) => pages[idx]).filter(Boolean);
    if (sectionPageIds?.length) {
      const wanted = new Set(sectionPageIds);
      const subset = pages.filter((p) => wanted.has(p.Id));
      if (subset.length > 0) return subset;
    }
    return pages;
  }, [pages, splitPageIndices, sectionPageIds]);
  const pageIds = useMemo(() => sectionPages.map((p) => p.Id), [sectionPages]);
  // "Show real values" for a tokenized section. The working copy (localData), which is
  // what is saved, keeps the tokens; the hook holds the revealed copy.
  const protectedPageIds = useMemo(() => pageIds.map(String), [pageIds]);
  const protectedValues = useProtectedValues({
    objectKey,
    sectionId: selectedSection?.sectionId ?? null,
    data: localData,
    setData: setLocalData,
    pageIds: protectedPageIds,
    readOnly: isReadOnly,
  });
  const shownInference = protectedValues.shown
    ? ((protectedValues.data?.inference_result as Record<string, unknown> | undefined) ?? null)
    : inferenceResult;
  const updateShownInference = (newValue: Record<string, unknown>) => {
    if (!protectedValues.shown) return updateInferenceResult(newValue);
    if (isReadOnly || !protectedValues.data) return;
    protectedValues.setData({ ...protectedValues.data, inference_result: newValue });
  };

  const documentClassType = (localData?.document_class as Record<string, unknown> | undefined)?.type as string | undefined;

  // The open section's class schema, for the structure controls and the save check.
  const classSchema = useMemo(
    () => (structureEdits ? findClassSchema(mergedConfig ?? null, documentClassType ?? null) : null),
    [structureEdits, mergedConfig, documentClassType],
  );
  // References in that schema its own `$defs` does not define. `derefLocal`, like the
  // backend, passes them through as they are, so nothing is offered or checked below one.
  const classSchemaUnresolved = useMemo(
    () => (classSchema ? [...new Set(unresolvedRefs(classSchema).map((r) => r.ref))] : []),
    [classSchema],
  );
  // What Add item, Add field and the null fill made since the section was loaded or
  // saved, so the save gives typed text in them its schema type (coerceFilledValues).
  const latestData = useRef(localData);
  latestData.current = localData;
  const structureEditing = useMemo<StructureEditing | null>(() => {
    // Not while real values are shown: those edits live outside the working copy until
    // they are turned back into tokens, and the structure edits act on the working copy.
    if (!classSchema || isReadOnly || protectedValues.shown) return null;
    const apply = (change: (data: Record<string, unknown>) => Record<string, unknown>, created?: ValuePath) => {
      const current = latestData.current;
      if (!current) return;
      const next = change(current);
      latestData.current = next;
      if (created) createdPaths.current = [...createdPaths.current, created];
      setLocalData(next);
      // A refusal describes the labels before this edit.
      setStructureError(null);
      // The controls are offered under a filter only on a section with no fields; once
      // an edit gives it some, show them all, or the new value and the controls vanish.
      setFilterMode('none');
    };
    const listAt = (path: ValuePath): unknown[] => {
      let node: unknown = latestData.current?.inference_result ?? latestData.current?.inferenceResult;
      for (const seg of path)
        node = node && typeof node === 'object' ? (node as Record<string | number, unknown>)[seg as never] : undefined;
      return Array.isArray(node) ? node : [];
    };
    return {
      schema: classSchema,
      addItem: (path) => apply((d) => addListItem(d, classSchema, path), [...path, listAt(path).length]),
      removeItem: (path, index) => {
        createdPaths.current = shiftCreated(createdPaths.current, path, index);
        removals.current = [...shiftRemovals(removals.current, path, index), { path, index }];
        apply((d) => removeListItem(d, path, index));
      },
      addField: (path, field) => apply((d) => addField(d, classSchema, path, field), [...path, field]),
      fill: (path) => apply((d) => fillNull(d, classSchema, path), path),
    };
  }, [classSchema, isReadOnly, protectedValues.shown]);

  const updateInferenceResult = (newValue: Record<string, unknown>) => {
    if (isReadOnly || !localData) return;
    const updated = { ...localData };
    if (updated.inference_result !== undefined) {
      updated.inference_result = newValue;
    } else if (updated.inferenceResult !== undefined) {
      updated.inferenceResult = newValue;
    } else {
      updated.inference_result = newValue;
    }
    setLocalData(updated);
  };

  /** Save the open section; resolves true on success. */
  const handleSave = async (): Promise<boolean> => {
    if (!selectedSection || !localData) return false;
    setIsSaving(true);
    setError(null);
    try {
      // Edits made while real values are shown live outside the working copy until they
      // are turned back into tokens; do that first, so Save stores them and never a
      // real value. A refusal saves nothing (the view shows why).
      const base = protectedValues.pendingEdits ? await protectedValues.applyPending() : localData;
      if (!base) return false;
      // A save must not break the class schema's list sizes or required fields, which
      // the JSON Editor tab can do; problems the loaded labels already had do not count.
      // Text typed into an empty number or boolean field is given its type first.
      let checked = base;
      if (classSchema) {
        let loaded: Record<string, unknown> = {};
        try {
          loaded = originalJson !== null ? (JSON.parse(originalJson) as Record<string, unknown>) : {};
        } catch {
          loaded = {};
        }
        const irKey = base.inference_result === undefined && base.inferenceResult !== undefined ? 'inferenceResult' : 'inference_result';
        const pick = (d: Record<string, unknown>) => d.inference_result ?? d.inferenceResult ?? {};
        if (base[irKey] !== undefined)
          checked = {
            ...base,
            [irKey]: coerceFilledValues(classSchema, pick(loaded), base[irKey], createdPaths.current, removals.current),
          };
        const problems = introducedViolations(classSchema, pick(loaded), pick(checked));
        if (problems.length > 0) {
          setStructureError(
            intl.formatMessage(messages.structureInvalid, {
              documentClass: documentClassType ?? '',
              // The first few, so a paste that breaks every row does not fill the screen.
              problems: intl.formatList(
                [
                  ...problems.slice(0, MAX_PROBLEMS_SHOWN).map((p) => problemText(p, intl)),
                  ...(problems.length > MAX_PROBLEMS_SHOWN
                    ? [intl.formatMessage(messages.problemsMore, { count: problems.length - MAX_PROBLEMS_SHOWN })]
                    : []),
                ],
                { type: 'conjunction' },
              ),
            }),
          );
          return false;
        }
      }
      setStructureError(null);
      // The server records the field edits (the section's `_editHistory` and the document's history).
      const dataToSave: Record<string, unknown> = { ...checked };
      const stored = await onSave(selectedSection.sectionId, dataToSave);
      const saved = (stored as Record<string, unknown> | undefined) ?? dataToSave;
      setLocalData(saved);
      setOriginalJson(JSON.stringify(saved, null, 2));
      createdPaths.current = [];
      removals.current = [];
      if (onSaved) onSaved(selectedSection.sectionId);
      return true;
    } catch (err) {
      logger.error('Error saving section:', err);
      setError({ message: messages.saveFailed, cause: err });
      return false;
    } finally {
      setIsSaving(false);
    }
  };

  useEffect(() => {
    if (onSavingChange) onSavingChange(isSaving);
  }, [isSaving]);

  // Autosave: a debounce, not a poll — it fires once, autosaveMs after the last edit.
  const saveRef = useRef(handleSave);
  saveRef.current = handleSave;
  // Edits made while real values are shown count too: handleSave turns them into
  // tokens before it saves, so the timer never stores a real value, and the screen's
  // "saving your latest edits" state clears as it does for any other edit.
  // Not after a failed conversion: each attempt is a server call and an audit record,
  // and the notice tells the reviewer to choose Apply edits to retry.
  // Ordinary edits included: every save converts the pending real-value edits first,
  // so a failed conversion would otherwise be retried through them.
  const autosavePending = !protectedValues.applyFailed && (hasChanges || protectedValues.pendingEdits);
  useEffect(() => {
    if (!autosaveMs || !autosavePending || isReadOnly || isSaving) return undefined;
    const timer = window.setTimeout(() => {
      void saveRef.current();
    }, autosaveMs);
    return () => window.clearTimeout(timer);
  }, [autosaveMs, autosavePending, isReadOnly, isSaving, localData, protectedValues.data]);

  const handleDiscard = () => {
    setStructureError(null);
    createdPaths.current = [];
    removals.current = [];
    protectedValues.reset();
    if (originalJson !== null) {
      setLocalData(JSON.parse(originalJson));
    }
    if (evaluation?.originalBaseline && evaluation.canEditBaseline) evaluation.setBaseline(evaluation.originalBaseline);
  };

  // The baseline edits made here, compared with the baseline as loaded or last saved.
  const baselineChanges = useMemo(
    () => (evaluation?.baseline ? diffLeafPaths(evaluation.originalBaseline, evaluation.baseline) : new Map()),
    [evaluation?.baseline, evaluation?.originalBaseline],
  );
  // Edits to real values count, so the leave-page guard and the bar's Save see them.
  const isDirty = hasChanges || baselineChanges.size > 0 || protectedValues.pendingEdits;

  useEffect(() => {
    if (onDirtyChange) onDirtyChange(isDirty);
  }, [isDirty]);

  // Covers tab close AND in-app navigation. Only the former was handled, and the
  // latter is how edits were actually lost: a route change is not a page unload,
  // so clicking a nav link discarded everything with no prompt at all.
  useUnsavedChangesGuard(isDirty, unsavedChangesMessage ?? intl.formatMessage(messages.unsavedChanges));

  // The parent's buttons read the latest state through these.
  const latest = useRef({ handleSave, handleDiscard, isDirty });
  latest.current = { handleSave, handleDiscard, isDirty };
  useEffect(() => {
    if (!controllerRef) return undefined;
    controllerRef.current = {
      save: async () => (latest.current.isDirty ? latest.current.handleSave() : true),
      discard: () => latest.current.handleDiscard(),
      isDirty: () => latest.current.isDirty,
    };
    return () => {
      controllerRef.current = null;
    };
  }, [controllerRef]);

  const handleFieldFocus = (geometry: Record<string, unknown> | null) => {
    setActiveFieldGeometry(geometry ?? null);
  };

  /*
   * Bring a requested field on screen, select it and focus it: the `?field=` link first,
   * then each review reason or Next alert (a new nonce repeats the same field). The
   * section switches first; the field is focused once that section's data has rendered,
   * hence the dependency on `localData` and `isLoading` rather than on the request alone.
   */
  const initialFocus = useMemo<FieldFocusRequest | null>(
    () => (focusFieldPath ? { sectionId: '', fieldPath: focusFieldPath, nonce: 0 } : null),
    [focusFieldPath],
  );
  const request = focusRequest ?? initialFocus;
  const [pendingFocus, setPendingFocus] = useState<FieldFocusRequest | null>(null);
  useEffect(() => {
    if (!request) return;
    setPendingFocus(request);
    if (request.sectionId && request.sectionId !== selectedSectionId && sections.some((s) => s.sectionId === request.sectionId)) {
      const target = request.sectionId;
      if (protectedValues.pendingEdits) {
        // Changing section resets the real-values view. Save its edits first (as
        // tokens); if that is refused, stay, and the view says why.
        void saveRef.current().then((saved) => {
          if (saved) setSelectedSectionId(target);
        });
      } else {
        setSelectedSectionId(target);
      }
    }
  }, [request?.nonce, request?.sectionId, request?.fieldPath]);
  useEffect(() => {
    if (!pendingFocus || !localData || isLoading) return undefined;
    if (pendingFocus.sectionId && pendingFocus.sectionId !== selectedSection?.sectionId) return undefined;
    const { fieldPath } = pendingFocus;
    if (!fieldPath) {
      setPendingFocus(null);
      return undefined;
    }
    setSelectedFieldPath(fieldPath);
    setActiveTabId('visual');
    const above = collapseKeysAbove(fieldPath);
    setCollapsedPaths((prev) => (above.some((k) => prev.has(k)) ? new Set([...prev].filter((k) => !above.includes(k))) : prev));
    // Defer to the paint that renders the fields; the node does not exist yet on the
    // tick that localData lands.
    const timer = window.setTimeout(() => {
      focusFieldNode(fieldPath);
      setPendingFocus(null);
    }, 100);
    return () => window.clearTimeout(timer);
  }, [pendingFocus, localData, isLoading, selectedSection?.sectionId]);

  const handleToggleCollapse = (pathKey: string) => {
    setCollapsedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(pathKey)) next.delete(pathKey);
      else next.add(pathKey);
      return next;
    });
  };

  const handleSectionChange = async (sectionId: string) => {
    if (confirmSectionSwitch && isDirty && !window.confirm(intl.formatMessage(messages.switchDiscardConfirm))) {
      return;
    }
    setSelectedSectionId(sectionId);
  };

  // The evaluation baseline (direct edit): shown only where the document has one.
  const baselineData = evaluation?.available ? evaluation.baseline : null;
  const canEditBaseline = !!evaluation?.canEditBaseline && !isReadOnly && !!baselineData;
  const baselineInference = baselineData
    ? ((baselineData.inference_result ?? baselineData.inferenceResult ?? baselineData) as Record<string, unknown>)
    : null;
  const updateBaselineInference = (next: Record<string, unknown>) => {
    if (!canEditBaseline || !baselineData || !evaluation) return;
    const updated = { ...baselineData };
    if (updated.inferenceResult !== undefined && updated.inference_result === undefined) updated.inferenceResult = next;
    else updated.inference_result = next;
    evaluation.setBaseline(updated);
  };
  const sectionPageNumbers = useMemo(
    () => (selectedSection?.pageIds ?? []).map((id) => Number(id)).filter((n) => !Number.isNaN(n)),
    [selectedSection?.pageIds],
  );
  const comparing = showEvaluation && !!baselineData;

  const ctx: SectionEditorContext = {
    data: localData,
    setData: (next) => {
      // A whole-result change: what the structure controls recorded no longer applies.
      createdPaths.current = [];
      removals.current = [];
      setLocalData(next);
    },
    selectedSectionId: selectedSection?.sectionId ?? selectedSectionId,
    hasChanges,
    structureEditable: !!structureEditing,
  };

  /* The open section's class comes from its loaded result, which may carry an unsaved
     edit; the others come from the payload. Falling back to the payload while the
     result is still loading keeps an entry from flashing "(no class)" at a section
     that has one. */
  const sectionLabel = (s: ReviewSectionRef): string =>
    sectionTabLabel(s.sectionId, s.sectionId === selectedSectionId && localData ? documentClassType : s.documentClass, intl);
  // The widget's buttons, right-aligned in its header: Show Evaluation (where the document
  // has a baseline), the section, the fields to show, then Edit Page Grouping. They act
  // on the editor, so they are hidden while `body` (the source document) is shown.
  // The section and the fields to show are dropdown buttons, as More Actions is, each
  // reading the current choice, which the open menu marks; the section one holds any
  // number of sections, and is shown for one too.
  const sectionOptions = sections.map((s) => ({ value: s.sectionId, label: sectionLabel(s) }));
  const currentSection = sectionOptions.find((o) => o.value === selectedSectionId) ?? sectionOptions[0];
  const fieldsShown = activeTabId === 'visual' && !isLoading && hasFieldValues;
  const filterValues: FilterValue[] = ['none', 'confidence-alerts', ...(evaluation?.available ? (['eval-mismatches'] as const) : [])];
  const widgetButtons = (
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      {protectedValues.controls}
      {evaluation?.available && (
        <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
          <Toggle
            checked={showEvaluation}
            disabled={evaluation.loading || !baselineData}
            onChange={({ detail }) => setShowEvaluation(detail.checked)}
          >
            <FormattedMessage {...messages.showEvaluation} />
          </Toggle>
          {evaluation.loading && <Spinner />}
        </SpaceBetween>
      )}
      <ButtonDropdown
        ariaLabel={intl.formatMessage(messages.sectionAriaLabel, { section: currentSection?.label ?? '' })}
        disabled={sections.length < 2 || !!protectedValues.blocksSectionChange}
        disabledReason={protectedValues.blocksSectionChange ?? undefined}
        expandToViewport
        items={sectionOptions.map((o) => ({
          id: o.value,
          text: o.label,
          itemType: 'checkbox' as const,
          checked: o.value === currentSection?.value,
        }))}
        onItemClick={({ detail }) => {
          if (detail.id !== currentSection?.value) void handleSectionChange(detail.id);
        }}
      >
        {currentSection?.label ?? <FormattedMessage {...messages.sectionFallback} />}
      </ButtonDropdown>
      {/* The filter applies to the Visual Editor's fields, so it is disabled on the JSON tab. */}
      <ButtonDropdown
        ariaLabel={intl.formatMessage(messages.filterAriaLabel, { filter: intl.formatMessage(filterMessages[filterMode]) })}
        disabled={!fieldsShown}
        expandToViewport
        items={filterValues.map((value) => ({
          id: value,
          text: intl.formatMessage(filterMessages[value]),
          itemType: 'checkbox' as const,
          checked: value === filterMode,
          ...(value === 'eval-mismatches' && !showEvaluation
            ? { disabled: true, disabledReason: intl.formatMessage(messages.filterNeedsEvaluation) }
            : {}),
        }))}
        onItemClick={({ detail }) => {
          const next = filterValues.find((value) => value === detail.id);
          if (next) setFilterMode(next);
        }}
      >
        <FormattedMessage {...filterMessages[filterMode]} />
      </ButtonDropdown>
      {regroup && (
        <Button
          disabled={!!regroup.disabledReason}
          disabledReason={regroup.disabledReason}
          loading={regroup.loading}
          onClick={regroup.onClick}
        >
          <FormattedMessage {...messages.editPageGrouping} />
        </Button>
      )}
    </SpaceBetween>
  );
  const noGeometry = !explainabilityInfo && localData ? intl.formatMessage(messages.noGeometry) : null;

  /** The Visual Editor's fields, through the field renderer. */
  const renderFields = () => (
    <FormFieldRenderer
      fieldKey={DOCUMENT_DATA_ROOT_KEY}
      value={shownInference}
      onChange={updateShownInference}
      isReadOnly={isReadOnly}
      onFieldFocus={handleFieldFocus}
      onFieldDoubleClick={handleFieldFocus}
      onFieldPathSelect={setSelectedFieldPath}
      editedFieldPaths={predictionChanges}
      path={[]}
      explainabilityInfo={explainabilityInfo}
      mergedConfig={mergedConfig ?? null}
      baselineValue={comparing ? baselineInference : null}
      showComparison={comparing}
      evaluationResults={comparing ? evaluation?.evaluationResults : null}
      sectionId={selectedSection?.sectionId ?? null}
      onBaselineChange={canEditBaseline ? updateBaselineInference : undefined}
      baselineChanges={baselineChanges}
      collapsedPaths={collapsedPaths}
      onToggleCollapse={handleToggleCollapse}
      // A section with no fields has nothing to filter, and its Show Fields menu is disabled.
      filterMode={hasFieldValues ? filterMode : 'none'}
      displayPath={[]}
      valueLabel={valueLabels}
      structureEditing={structureEditing}
    />
  );
  // Why the structure controls are not shown: a Show Fields filter hides them, or the
  // section's class schema cannot be read.
  let structureNote: React.ReactNode = null;
  if (structureEditing && filterMode !== 'none' && hasFieldValues) {
    structureNote = (
      <Box variant="small" color="text-body-secondary">
        <FormattedMessage {...messages.structureFiltered} />
      </Box>
    );
  } else if (structureEdits && !classSchema && !isReadOnly && localData && documentClassType) {
    structureNote = (
      <Box variant="small" color="text-body-secondary">
        <FormattedMessage {...messages.structureNoSchema} values={{ documentClass: documentClassType }} />
      </Box>
    );
  }

  // The page image stays in view while the fields scroll, and the fields pane is sized
  // to the viewport rather than a fixed height.
  const panes = (
    <div style={{ display: 'flex', gap: '16px', alignItems: 'flex-start' }}>
      <div style={{ flex: 1, minWidth: 0, position: 'sticky', top: 0 }}>
        {pagesLoading && (
          <Box textAlign="center" padding="xl">
            <Spinner /> <FormattedMessage {...messages.renderingPages} />
          </Box>
        )}
        {pagesNotice}
        {protectedValues.originalPages ??
          (!pagesLoading && sectionPages.length > 0 && (
            <PageImageViewer pageIds={pageIds} documentPages={sectionPages} activeFieldGeometry={activeFieldGeometry} />
          ))}
        {noGeometry && (
          <Box variant="small" color="text-body-secondary">
            {noGeometry}
          </Box>
        )}
      </div>

      <div style={{ flex: 1, minWidth: 0, maxHeight: WIDGET_PANE_HEIGHT, overflowY: 'auto' }}>
        {isLoading && (
          <Box textAlign="center" padding="xl">
            <Spinner /> <FormattedMessage {...messages.loadingSection} />
          </Box>
        )}
        {!isLoading && localData && (
          <Tabs
            activeTabId={activeTabId}
            onChange={({ detail }) => setActiveTabId(detail.activeTabId)}
            tabs={[
              {
                id: 'visual',
                label: intl.formatMessage(messages.tabVisual),
                content: (
                  <SpaceBetween size="s">
                    {protectedValues.notice}
                    {classSlot && classSlot(ctx)}
                    {/* The class comparison is shown whenever a baseline exists: the
                          per-field comparison stays behind Show Evaluation. */}
                    {baselineData && evaluation && (
                      <SectionClassEvaluation
                        index={evaluation.classificationIndex}
                        pageNumbers={sectionPageNumbers}
                        predictedClass={documentClassType}
                        baselineClass={(baselineData.document_class as Record<string, unknown> | undefined)?.type as string | undefined}
                      />
                    )}
                    {comparing && (
                      <Alert type="info" header={intl.formatMessage(messages.comparisonHeader)}>
                        <FormattedMessage {...messages.comparisonBody} />
                      </Alert>
                    )}
                    {baselineData && !showEvaluation && (
                      <Box variant="small" color="text-body-secondary">
                        <FormattedMessage {...messages.baselineHint} values={{ b: bold }} />
                      </Box>
                    )}
                    {structureNote}
                    {structureEditing && classSchemaUnresolved.length > 0 && (
                      <Alert type="warning">
                        <FormattedMessage
                          {...messages.structureUnresolvedRefs}
                          values={{
                            documentClass: documentClassType ?? '',
                            refs: classSchemaUnresolved.join(', '),
                          }}
                        />
                      </Alert>
                    )}
                    {hasFieldValues ? (
                      <>
                        {/* One affordance for the selected field rather than a button on
                              every one of them: a bank statement section runs to hundreds of
                              fields, and the reviewer has already clicked the one they mean
                              in order to look at it. */}
                        {buildFieldLink && selectedFieldPath && (
                          <FormField
                            label={intl.formatMessage(messages.fieldLinkLabel)}
                            description={
                              <FormattedMessage {...messages.fieldLinkDescription} values={{ path: selectedFieldPath, b: bold }} />
                            }
                          >
                            <CopyToClipboard
                              variant="button"
                              copyButtonText={intl.formatMessage(messages.fieldLinkCopy)}
                              textToCopy={buildFieldLink(selectedFieldPath)}
                              copySuccessText={intl.formatMessage(messages.fieldLinkCopied)}
                              copyErrorText={intl.formatMessage(messages.fieldLinkCopyFailed)}
                            />
                          </FormField>
                        )}
                        {renderFields()}
                      </>
                    ) : (
                      <>
                        {emptyFieldsSlot ? (
                          emptyFieldsSlot(ctx)
                        ) : (
                          <Alert type="info" header={intl.formatMessage(messages.noValuesHeader)}>
                            {inferenceResult ? (
                              <FormattedMessage {...messages.noValuesEmpty} />
                            ) : (
                              <FormattedMessage {...messages.noValuesMissing} />
                            )}
                          </Alert>
                        )}
                        {/* An empty or missing result can still be filled in from the schema. */}
                        {structureEditing && renderFields()}
                      </>
                    )}
                  </SpaceBetween>
                ),
              },
              {
                id: 'json',
                label: intl.formatMessage(messages.tabJson),
                content: (
                  <JSONEditorTab
                    predictionData={protectedValues.shown ? protectedValues.data : localData}
                    baselineData={baselineData}
                    isReadOnly={isReadOnly || protectedValues.shown}
                    onPredictionChange={(data) => {
                      // A whole-result edit can move or replace rows, so what the
                      // structure controls recorded about them no longer applies.
                      createdPaths.current = [];
                      removals.current = [];
                      setLocalData(data);
                    }}
                    onBaselineChange={canEditBaseline && evaluation ? (data) => evaluation.setBaseline(data) : undefined}
                    showBaseline={comparing}
                    isBaselineAvailable={!!evaluation?.available}
                    loadingEvaluation={!!evaluation?.loading}
                    predictionTitle={valueLabels.panelTitle}
                  />
                ),
              },
            ]}
          />
        )}
      </div>
    </div>
  );

  return (
    <Container
      header={
        <Header variant="h2" actions={body ? undefined : widgetButtons}>
          <FormattedMessage {...editScreenSharedMessages.documentEditor} />
        </Header>
      }
    >
      <SpaceBetween size="s">
        {!body && headerExtras && headerExtras(ctx)}
        {structureError && (
          <Alert type="error" dismissible onDismiss={() => setStructureError(null)}>
            {structureError}
          </Alert>
        )}
        {error && (
          <Alert type="error">
            <FormattedMessage {...error.message} values={{ error: editPageErrorText(error.cause, intl) }} />
          </Alert>
        )}
        {body ?? panes}
      </SpaceBetween>
    </Container>
  );
};

export default SectionEditor;
