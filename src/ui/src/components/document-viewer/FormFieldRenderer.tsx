// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable prettier/prettier */

// The recursive form renderer (and its comparison-key helpers) of the edit page's
// Visual Editor tab (SectionEditor). Pure presentational: no S3/API calls;
// everything it needs arrives via props, apart from the UI locale (`useFormatters`, `useIntl`).

import React, { memo } from 'react';
import {
  Box,
  SpaceBetween,
  FormField,
  Input,
  Checkbox,
  Button,
  ButtonDropdown,
} from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import { getFieldConfidenceInfo } from '../common/confidence-alerts-utils';
import { valueSourceLabel } from '../common/labels';
import FieldGeometryAffordance from '../common/FieldGeometryAffordance';
import { hasAnyDrawableGeometry, summariseGeometryCoverage, type GeometryCoverage } from '../common/geometry-coverage';
import { useFormatters } from '../../i18n/format';
import { listEditing, missingFields, nullFillKind, type StructureEditing } from '../common/structure-edits';
import { DOCUMENT_DATA_ROOT_KEY } from '../edit-screen/field-focus';

/** Stands in at every level below the root, which does not render the count. */
const EMPTY_COVERAGE: GeometryCoverage = { located: 0, total: 0, unlocatedWithValue: 0 };
/** Where a list's structure controls are found again, to move focus after a remove. */
const STRUCTURE_LIST_SELECTOR = '[data-structure-list]';
const STRUCTURE_REMOVE_SELECTOR = '[data-structure-remove]';
const STRUCTURE_ADD_SELECTOR = '[data-structure-add]';
const STRUCTURE_ROOT_KEY = '(root)';
import type { BoxProps } from '@cloudscape-design/components';
import { colorBackgroundCellShaded, colorBackgroundStatusInfo, colorBackgroundStatusWarning, colorBorderDividerDefault, colorBorderStatusInfo, colorBorderStatusWarning, colorTextBodyDefault, colorTextEmpty } from '@cloudscape-design/design-tokens';

// Extended Box props to allow native HTML attributes that Cloudscape passes through at runtime
type ExtendedBoxProps = BoxProps & React.HTMLAttributes<HTMLDivElement>;
const ExtBox = Box as React.ComponentType<ExtendedBoxProps>;

const logger = new ConsoleLogger('FormFieldRenderer');

const messages = defineMessages<{
  rootHeading: NoMessageValues;
  edited: NoMessageValues;
  baselineEdited: NoMessageValues;
  mismatch: NoMessageValues;
  match: NoMessageValues;
  confidence: { readonly confidence: string };
  confidenceWithThreshold: { readonly confidence: string; readonly threshold: string };
  editedNoConfidence: NoMessageValues;
  evalScore: { readonly score: string };
  evalScoreWithReason: { readonly score: string; readonly reason: string };
  method: { readonly method: string };
  weight: { readonly weight: string };
  copyPredictedToBaseline: NoMessageValues;
  copyBaselineToPredicted: NoMessageValues;
  expectedBaseline: NoMessageValues;
  nullPlaceholder: NoMessageValues;
  groupScore: { readonly score: string };
  groupScoreWithReason: { readonly score: string; readonly reason: string };
  coverage: { readonly located: number; readonly total: number };
  coverageInSection: { readonly located: number; readonly total: number };
  coverageUnlocatedValues: { readonly count: number };
  coverageUnlocatedValuesInSection: { readonly count: number };
  itemCount: { readonly label: string; readonly count: number };
  listScore: { readonly score: string };
  listScoreWithReason: { readonly score: string; readonly reason: string };
  addItem: NoMessageValues;
  addItemAriaLabel: { readonly label: string };
  addItemAtMax: { readonly max: number };
  removeItemAriaLabel: { readonly index: number; readonly label: string };
  removeItemAtMin: { readonly min: number };
  addField: NoMessageValues;
  addFieldAriaLabel: { readonly label: string };
  fillFields: NoMessageValues;
  fillFieldsAriaLabel: { readonly label: string };
}>({
  rootHeading: {
    id: 'documents.formField.rootHeading',
    defaultMessage: 'Document Data',
    description: "Heading of the open section's fields in the Visual Editor tab of the edit page's section editor.",
  },
  edited: {
    id: 'documents.formField.edited',
    defaultMessage: '✏️ Edited',
    description:
      "Badge beside a field's name in the Visual Editor tab of the edit page's section editor, once the user has changed the field's value.",
  },
  baselineEdited: {
    id: 'documents.formField.baselineEdited',
    defaultMessage: '✏️ Baseline Edited',
    description:
      "Badge beside a field's name in the Visual Editor tab of the edit page's section editor, once the user has changed the field's evaluation baseline value.",
  },
  mismatch: {
    id: 'documents.formField.mismatch',
    defaultMessage: '⚠ Mismatch',
    description:
      "Badge beside a field's name in the Visual Editor tab of the edit page's section editor while Show Evaluation is on, when the field's value differs from the evaluation baseline.",
  },
  match: {
    id: 'documents.formField.match',
    defaultMessage: '✓ Match',
    description:
      "Badge beside a field's name in the Visual Editor tab of the edit page's section editor while Show Evaluation is on, when the field's value agrees with the evaluation baseline.",
  },
  confidence: {
    id: 'documents.formField.confidence',
    defaultMessage: 'Confidence: {confidence}',
    description:
      "Under a field's name in the Visual Editor tab of the edit page's section editor: the model's confidence in the value. {confidence} is a percentage, already formatted.",
  },
  confidenceWithThreshold: {
    id: 'documents.formField.confidenceWithThreshold',
    defaultMessage: 'Confidence: {confidence} / Threshold: {threshold}',
    description:
      "Under a field's name in the Visual Editor tab of the edit page's section editor: the model's confidence in the value, and the confidence the field needs. {confidence} and {threshold} are percentages, already formatted.",
  },
  editedNoConfidence: {
    id: 'documents.formField.editedNoConfidence',
    defaultMessage: "Edited — the model's confidence no longer applies",
    description:
      "Under a field's name in the Visual Editor tab of the edit page's section editor, in place of the model's confidence, once the user has changed the value.",
  },
  evalScore: {
    id: 'documents.formField.evalScore',
    defaultMessage: 'Eval Score: {score}',
    description:
      "Under a field's name in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the field's evaluation score. {score} is a percentage, already formatted.",
  },
  evalScoreWithReason: {
    id: 'documents.formField.evalScoreWithReason',
    defaultMessage: 'Eval Score: {score} - {reason}',
    description:
      "Under a field's name in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the field's evaluation score and the evaluator's reason. {score} is a percentage, already formatted; {reason} is the evaluator's text, shown as is.",
  },
  method: {
    id: 'documents.formField.method',
    defaultMessage: 'Method: {method}',
    description:
      "Under a field's name or a list's heading in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the evaluation method. {method} is the method's name, shown as is.",
  },
  weight: {
    id: 'documents.formField.weight',
    defaultMessage: 'Weight: {weight}',
    description:
      "Under a field's name in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the field's weight in the evaluation. {weight} is a number, already formatted.",
  },
  copyPredictedToBaseline: {
    id: 'documents.formField.copyPredictedToBaseline',
    defaultMessage: 'Copy predicted value to baseline',
    description:
      "Screen-reader label of the button beside a field's value in the Visual Editor tab of the edit page's section editor that copies the value into the evaluation baseline.",
  },
  copyBaselineToPredicted: {
    id: 'documents.formField.copyBaselineToPredicted',
    defaultMessage: 'Copy baseline value to predicted',
    description:
      "Screen-reader label of the button beside a field's evaluation baseline value in the Visual Editor tab of the edit page's section editor that copies it into the field's value.",
  },
  expectedBaseline: {
    id: 'documents.formField.expectedBaseline',
    defaultMessage: 'Expected (baseline):',
    description:
      "Label before a field's evaluation baseline value in the Visual Editor tab of the edit page's section editor while Show Evaluation is on.",
  },
  nullPlaceholder: {
    id: 'documents.formField.nullPlaceholder',
    defaultMessage: 'null (enter value to change)',
    description:
      "Placeholder of the input of a field whose value is null, in the Visual Editor tab of the edit page's section editor. null is the JSON value, kept as is.",
  },
  groupScore: {
    id: 'documents.formField.groupScore',
    defaultMessage: 'Group Score: {score}',
    description:
      "Under a group's heading in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the group's evaluation score. {score} is a percentage, already formatted.",
  },
  groupScoreWithReason: {
    id: 'documents.formField.groupScoreWithReason',
    defaultMessage: 'Group Score: {score} - {reason}',
    description:
      "Under a group's heading in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the group's evaluation score and the evaluator's reason. {score} is a percentage, already formatted; {reason} is the evaluator's text, shown as is.",
  },
  coverage: {
    id: 'documents.formField.coverage',
    defaultMessage: '{located} of {total, plural, one {# field} other {# fields}} have a bounding box',
    description:
      "Under the heading of the open section's fields in the Visual Editor tab of the edit page's section editor: how many of the section's fields have a bounding box on the page image. {located} and {total} are numbers of fields.",
  },
  coverageInSection: {
    id: 'documents.formField.coverageInSection',
    defaultMessage: '{located} of {total, plural, one {# field} other {# fields}} have a bounding box in this section',
    description:
      "Under the heading of the open section's fields in the Visual Editor tab of the edit page's section editor, while the Show fields menu leaves some fields out: how many of the whole section's fields have a bounding box on the page image. {located} and {total} are numbers of fields.",
  },
  coverageUnlocatedValues: {
    id: 'documents.formField.coverageUnlocatedValues',
    defaultMessage: 'Fields with a value but no bounding box: {count}',
    description:
      "Under the line counting the open section's fields that have a bounding box, in the Visual Editor tab of the edit page's section editor, when some fields have none and the section has a bounding box somewhere: how many of the whole section's fields without a bounding box still hold an extracted value, as opposed to being empty. {count} is a number of fields.",
  },
  coverageUnlocatedValuesInSection: {
    id: 'documents.formField.coverageUnlocatedValuesInSection',
    defaultMessage: 'Fields in this section with a value but no bounding box: {count}',
    description:
      "Under the line counting the open section's fields that have a bounding box, in the Visual Editor tab of the edit page's section editor, when some fields have none, the section has a bounding box somewhere, and the Show fields menu leaves some fields out: how many of the whole section's fields without a bounding box still hold an extracted value, as opposed to being empty. {count} is a number of fields.",
  },
  itemCount: {
    id: 'documents.formField.itemCount',
    defaultMessage: '{label} ({count, plural, one {# item} other {# items}})',
    description:
      "Heading of a list in the Visual Editor tab of the edit page's section editor: its name and how many items it holds. {label} is the list field's name, as the document holds it (followed by its confidence in parentheses when the results give one).",
  },
  listScore: {
    id: 'documents.formField.listScore',
    defaultMessage: 'List Score: {score}',
    description:
      "Under a list's heading in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the list's evaluation score. {score} is a percentage, already formatted.",
  },
  listScoreWithReason: {
    id: 'documents.formField.listScoreWithReason',
    defaultMessage: 'List Score: {score} - {reason}',
    description:
      "Under a list's heading in the Visual Editor tab of the edit page's section editor while Show Evaluation is on: the list's evaluation score and the evaluator's reason. {score} is a percentage, already formatted; {reason} is the evaluator's text, shown as is.",
  },
  addItem: {
    id: 'documents.formField.addItem',
    defaultMessage: 'Add item',
    description:
      "Button under a list (such as an invoice's line items) in the Visual Editor tab of the ground-truth editor of a Test Studio document: adds an empty item to the list, with every field the class schema gives its items.",
  },
  addItemAriaLabel: {
    id: 'documents.formField.addItemAriaLabel',
    defaultMessage: 'Add an item to {label}',
    description:
      "Screen-reader name of the Add item button under a list in the Visual Editor tab of the ground-truth editor of a Test Studio document. {label} is the list's path in the results (such as LineItems, or Groups[1].Items for a list in a row of another list), shown as is, or the name of an empty list being filled in.",
  },
  addItemAtMax: {
    id: 'documents.formField.addItemAtMax',
    defaultMessage: 'The class schema allows at most {max, plural, one {# item} other {# items}} in this list.',
    description:
      "Why the Add item button under a list in the ground-truth editor of a Test Studio document is unavailable: the list already holds the most items its schema's maxItems allows. {max} is that number.",
  },
  removeItemAriaLabel: {
    id: 'documents.formField.removeItemAriaLabel',
    defaultMessage: 'Remove item {index} of {label}',
    description:
      "Screen-reader name of the remove button beside each item of a list in the Visual Editor tab of the ground-truth editor of a Test Studio document. {index} is the item's position, counting from 1; {label} is the list's path in the results (such as LineItems, or Groups[1].Items for a list in a row of another list), shown as is.",
  },
  removeItemAtMin: {
    id: 'documents.formField.removeItemAtMin',
    defaultMessage: 'The class schema requires at least {min, plural, one {# item} other {# items}} in this list.',
    description:
      "Why the remove button beside a list item in the ground-truth editor of a Test Studio document is unavailable: the list holds the fewest items its schema's minItems allows. {min} is that number.",
  },
  addField: {
    id: 'documents.formField.addField',
    defaultMessage: 'Add field',
    description:
      "Menu button under a group of fields (or the open section's fields) in the Visual Editor tab of the ground-truth editor of a Test Studio document. It lists the fields the class schema declares that the extraction left out; choosing one adds it, empty.",
  },
  addFieldAriaLabel: {
    id: 'documents.formField.addFieldAriaLabel',
    defaultMessage: 'Add a field to {label}',
    description:
      "Screen-reader name of the Add field menu button in the Visual Editor tab of the ground-truth editor of a Test Studio document. {label} is the group's path in the results (such as Vendor, or LineItems[1] for a list row), shown as is, or Document Data for the open section's own fields.",
  },
  fillFields: {
    id: 'documents.formField.fillFields',
    defaultMessage: 'Add its fields',
    description:
      "Button in place of the input of an empty (null) group of fields, such as an address the extraction did not find, in the Visual Editor tab of the ground-truth editor of a Test Studio document: replaces the null with the group's fields from the class schema, each empty.",
  },
  fillFieldsAriaLabel: {
    id: 'documents.formField.fillFieldsAriaLabel',
    defaultMessage: 'Add the fields of {label}',
    description:
      "Screen-reader name of the Add its fields button of an empty group of fields in the ground-truth editor of a Test Studio document. {label} is the group's name, as the document holds it.",
  },
});

// Build the canonical Stickler comparison key for a field from its render path.
// e.g. path=["LineItems", 0, "Description"] -> "LineItems[0].Description".
// NOTE: `path` already INCLUDES the current field key (children are rendered
// with path={[...path, key]} and array items with path={[...path, index]}), so
// the field key must NOT be appended again here. The "Document Data" synthetic
// root and undefined segments are ignored, and numeric segments become
// "[index]" subscripts on the preceding field name.
const buildComparisonKey = (path: (string | number)[]): string => {
  const segments = path.filter((p) => p !== undefined && p !== DOCUMENT_DATA_ROOT_KEY);
  let key = '';
  for (const seg of segments) {
    if (typeof seg === 'number') {
      key += `[${seg}]`;
    } else {
      key += key ? `.${seg}` : String(seg);
    }
  }
  return key;
};

// Find the nested field_comparison_details entry whose canonical key matches
// this field's render path. Returns the matching detail (with the per-field
// evaluation_method/weight the backend annotates) or null.
const findNestedComparisonDetail = (
  evaluationResults: Record<string, unknown> | null,
  sectionId: unknown,
  comparisonKey: string,
): Record<string, unknown> | null => {
  const sectionResults = evaluationResults?.section_results as Record<string, unknown>[] | undefined;
  if (!sectionResults || !comparisonKey) return null;
  let sectionResult = sectionResults.find((sr) => String(sr.section_id) === String(sectionId));
  if (!sectionResult && sectionResults.length === 1) {
    [sectionResult] = sectionResults;
  }
  const attributes = sectionResult?.attributes as Record<string, unknown>[] | undefined;
  if (!attributes?.length) return null;
  for (const attr of attributes) {
    const details = attr.field_comparison_details as Record<string, unknown>[] | undefined;
    if (Array.isArray(details)) {
      for (const detail of details) {
        if (String(detail.expected_key || '') === comparisonKey) {
          return detail;
        }
      }
    }
  }
  return null;
};

// Memoized component to render a form field based on its type
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const FormFieldRenderer = memo<Record<string, any>>(
  ({
    fieldKey,
    value,
    onChange,
    onBaselineChange, // New prop for baseline editing
    isReadOnly,
    confidence,
    geometry,
    onFieldFocus,
    onFieldDoubleClick,
    // Notified with the canonical path of the clicked field ("LineItems[0].Rate"),
    // whether or not it has geometry. Separate from onFieldFocus, which carries a
    // bounding box and therefore cannot fire for a field the OCR did not locate —
    // so it cannot be used to tell which field is selected.
    onFieldPathSelect,
    path = [],
    explainabilityInfo = null,
    mergedConfig = null,
    baselineValue = null,
    showComparison = false,
    evaluationResults = null,
    sectionId = null,
    collapsedPaths = new Set(),
    onToggleCollapse,
    filterMode = 'none', // 'none', 'confidence-alerts', 'eval-mismatches'
    displayPath = [], // Separate path for collapse tracking (includes "Document Data" and display keys)
    // Change tracking props
    predictionChanges = new Map(),
    /**
     * Edited field paths WITH array indices preserved, for the provenance and
     * confidence decisions.
     *
     * `predictionChanges` is keyed on a path with array indices stripped — a
     * convention shared by both of its producers and by `trackingPath` below. That
     * is tolerable for the ✏️ badge it originally drove, but not for asserting
     * authorship: editing `LineItems[3].Rate` sets the key `LineItems.Rate`, which
     * every row's Rate cell also computes, so all of them would claim "Your value:"
     * and lose the model's confidence on values nobody touched.
     *
     * Supplied only by the ground-truth editor. Callers that do not pass it keep
     * the collapsed-key behaviour exactly, so the modal's own tracking (and
     * `baselineChanges`, which shares the collapsed key) is untouched.
     */
    editedFieldPaths = null,
    baselineChanges = new Map(),
    _onRevertPrediction = null,
    _onRevertBaseline = null,
    /** The value labels ({ value, changed }): prediction wording unless the values are ground truth. */
    valueLabel: valueLabelProp,
    /**
     * Add item, remove item and Add field, from the class schema. Supplied by the
     * ground-truth editor of a Test Studio document only; omitted, the renderer offers
     * none of them.
     */
    structureEditing = null,
  }) => {
    const intl = useIntl();
    const { formatFixed, formatPercent } = useFormatters();
    /** The default value labels: the values are model predictions. */
    const valueLabel = valueLabelProp ?? valueSourceLabel(intl, null);
    /**
     * Whether to offer the structure controls here. Not while a filter hides fields
     * (an added item would be hidden as it is added), nor while comparing with an
     * evaluation baseline, whose items are matched by position.
     */
    const structure: StructureEditing | null =
      structureEditing && !isReadOnly && filterMode === 'none' && !showComparison ? (structureEditing as StructureEditing) : null;
    // Calculate path key for collapse state using displayPath
    const pathKey = [...displayPath, fieldKey].join('.');
    const isCollapsed = collapsedPaths.has(pathKey);

    /**
     * How many of this section's fields have a bounding box.
     *
     * Only at the root, which is the only level that renders it. This component
     * recurses, and the walk is over the value subtree, so computing it at every
     * level costs depth × nodes on a table-heavy document for a line that is
     * drawn once.
     */
    const coverage = path.length === 0 ? summariseGeometryCoverage(value, explainabilityInfo) : EMPTY_COVERAGE;

    /**
     * Whether this document produced any boxes at all, which decides whether a
     * field's own value explains anything about its missing box.
     *
     * ⚠️ Derived from `explainabilityInfo`, never from `coverage`. This component
     * recurses and each level recomputes from its own props, so a count taken
     * over the local `value` is zero at a leaf — which read as "nothing to judge
     * from", flipped this to true, and made every row of a box-less document
     * claim its value could not be matched on the page.
     *
     * With no `explainability_info` at all there is genuinely nothing to judge
     * from, and that is not the same claim as "no boxes were produced": it reads
     * as available, and the per-field reasons apply instead.
     */
    const geometryAvailable = !explainabilityInfo || hasAnyDrawableGeometry(explainabilityInfo);

    // Helper to check if a value has confidence alerts (recursively)
    const hasConfidenceAlertInTree = (
      val: unknown,
      currentFilteredPath: (string | number)[],
      explainInfo: Record<string, unknown> | Record<string, unknown>[] | null,
      config: Record<string, unknown> | null,
    ): boolean => {
      // Handle null/undefined values - they can still have low confidence in explainability_info
      if (val === null || val === undefined) {
        const fieldInfo = getFieldConfidenceInfo(fieldKey, explainInfo, currentFilteredPath, config);
        if (fieldInfo.hasConfidenceInfo && fieldInfo.displayMode === 'with-threshold' && !fieldInfo.isAboveThreshold) {
          return true;
        }
        return false;
      }

      // For primitives, check if this field has low confidence
      if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
        const fieldInfo = getFieldConfidenceInfo(fieldKey, explainInfo, currentFilteredPath, config);
        if (fieldInfo.hasConfidenceInfo && fieldInfo.displayMode === 'with-threshold' && !fieldInfo.isAboveThreshold) {
          return true;
        }
      }

      // For objects, check each property
      if (typeof val === 'object' && val !== null && !Array.isArray(val)) {
        return Object.entries(val).some(([k, v]) => {
          const nestedPath = [...currentFilteredPath, k];
          return hasConfidenceAlertInTreeDeep(v, k, nestedPath, explainInfo, config);
        });
      }

      // For arrays, check each item
      if (Array.isArray(val)) {
        return val.some((item, idx) => {
          const nestedPath = [...currentFilteredPath, idx];
          return hasConfidenceAlertInTreeDeep(item, `[${idx}]`, nestedPath, explainInfo, config);
        });
      }

      return false;
    };

    // Deep helper that takes fieldKey as parameter
    const hasConfidenceAlertInTreeDeep = (
      val: unknown,
      fKey: string,
      currentFilteredPath: (string | number)[],
      explainInfo: Record<string, unknown> | Record<string, unknown>[] | null,
      config: Record<string, unknown> | null,
    ): boolean => {
      // Handle null/undefined values - they can still have low confidence in explainability_info
      if (val === null || val === undefined) {
        const fieldInfo = getFieldConfidenceInfo(fKey, explainInfo, currentFilteredPath.slice(0, -1), config);
        if (fieldInfo.hasConfidenceInfo && fieldInfo.displayMode === 'with-threshold' && !fieldInfo.isAboveThreshold) {
          return true;
        }
        return false;
      }

      if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
        const fieldInfo = getFieldConfidenceInfo(fKey, explainInfo, currentFilteredPath.slice(0, -1), config);
        if (fieldInfo.hasConfidenceInfo && fieldInfo.displayMode === 'with-threshold' && !fieldInfo.isAboveThreshold) {
          return true;
        }
      }

      if (typeof val === 'object' && val !== null && !Array.isArray(val)) {
        return Object.entries(val).some(([k, v]) => {
          const nestedPath = [...currentFilteredPath, k];
          return hasConfidenceAlertInTreeDeep(v, k, nestedPath, explainInfo, config);
        });
      }

      if (Array.isArray(val)) {
        return val.some((item, idx) => {
          const nestedPath = [...currentFilteredPath, idx];
          return hasConfidenceAlertInTreeDeep(item, `[${idx}]`, nestedPath, explainInfo, config);
        });
      }

      return false;
    };

    // Helper to check if a value has eval mismatches (recursively)
    const hasEvalMismatchInTree = (
      val: unknown,
      baseval: unknown,
      evalResults: Record<string, unknown> | null,
      secId: unknown,
    ): boolean => {
      if (!evalResults?.section_results) return false;

      // For primitives, check direct mismatch
      if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
        if (baseval !== null && JSON.stringify(val) !== JSON.stringify(baseval)) {
          return true;
        }
      }

      // For objects, check each property
      if (typeof val === 'object' && val !== null && !Array.isArray(val)) {
        return Object.entries(val).some(([k, v]) => {
          const nestedBaseline = baseval && typeof baseval === 'object' ? (baseval as Record<string, unknown>)[k] : null;
          return hasEvalMismatchInTree(v, nestedBaseline, evalResults, secId);
        });
      }

      // For arrays, check each item
      if (Array.isArray(val)) {
        return val.some((item, idx) => {
          const nestedBaseline = baseval && Array.isArray(baseval) ? baseval[idx] : null;
          return hasEvalMismatchInTree(item, nestedBaseline, evalResults, secId);
        });
      }

      return false;
    };

    // Get confidence information from explainability data (for all fields)
    // Filter out structural keys from the path for explainability lookup
    // We need to remove top-level keys like 'inference_result', 'explainability_info', 'Document Data', etc.
    const structuralKeys = ['inference_result', 'inferenceResult', 'explainability_info', DOCUMENT_DATA_ROOT_KEY];
    let filteredPath = path.filter((pathSegment: string) => !structuralKeys.includes(pathSegment) && typeof pathSegment !== 'undefined');

    // Remove the field name itself from the path if it's the last element
    // The path should point to the parent container, not include the field name
    if (filteredPath.length > 0 && filteredPath[filteredPath.length - 1] === fieldKey) {
      filteredPath = filteredPath.slice(0, -1);
    }

    // Check if this field should be filtered out
    const shouldFilterEval = filterMode === 'eval-mismatches' && showComparison;
    const shouldFilterConfidence = filterMode === 'confidence-alerts';

    const hasMismatchInSubtree = shouldFilterEval ? hasEvalMismatchInTree(value, baselineValue, evaluationResults, sectionId) : true;

    // When checking for confidence alerts in a subtree, we need to include the current fieldKey in the path
    // so that the recursive check can properly navigate the explainability data structure.
    // Without this, paths like "ServiceInformation.[1].Charges" would incorrectly try to navigate
    // explainabilityData[1] instead of explainabilityData.ServiceInformation[1]
    // However:
    // 1. For array items, fieldKey is a display string like "[1]" which shouldn't be added to the path
    //    because the numeric index is already present in the path from the parent's recursive call.
    // 2. For primitive/leaf fields, don't add fieldKey because hasConfidenceAlertInTree uses fieldKey
    //    separately when calling getFieldConfidenceInfo - adding it would cause duplication.
    const isArrayItemDisplay = fieldKey.startsWith('[') && fieldKey.endsWith(']');
    const isPrimitiveValue = typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean' || value === null;
    const pathForAlertCheck =
      structuralKeys.includes(fieldKey) || isArrayItemDisplay || isPrimitiveValue ? filteredPath : [...filteredPath, fieldKey];
    const hasConfidenceAlertInSubtree = shouldFilterConfidence
      ? hasConfidenceAlertInTree(value, pathForAlertCheck, explainabilityInfo, mergedConfig)
      : true;

    // If filter is active and no matches in subtree, hide this field (except root)
    if (shouldFilterEval && !hasMismatchInSubtree && fieldKey !== DOCUMENT_DATA_ROOT_KEY) {
      return null;
    }
    if (shouldFilterConfidence && !hasConfidenceAlertInSubtree && fieldKey !== DOCUMENT_DATA_ROOT_KEY) {
      return null;
    }

    // Look up evaluation result for this field from evaluationResults
    let evalResult = null;
    if (showComparison && evaluationResults?.section_results) {
      // Get section result (use first if only one)
      let sectionResult = evaluationResults.section_results.find(
        (sr: Record<string, unknown>) => String(sr.section_id) === String(sectionId),
      );
      if (!sectionResult && evaluationResults.section_results.length === 1) {
        sectionResult = evaluationResults.section_results[0];
      }

      if (sectionResult?.attributes?.length > 0) {
        // First, try an exact match on the canonical comparison key
        // (e.g. "LineItems[0].Description" or "checks[0].bankInfo.bank"). This
        // is how per-list-item leaf fields arrive - as flat entries carrying the
        // backend-annotated per-field evaluation_method and weight. Restrict this
        // to scalar (non-object, non-array) leaves; object/array nodes have their
        // own group/array eval handling and must not be driven by an aggregate
        // detail that happens to share their path.
        const isScalarLeaf = value === null || typeof value !== 'object';
        const comparisonKey = isScalarLeaf ? buildComparisonKey(path) : '';
        const keyedDetail = comparisonKey
          ? findNestedComparisonDetail(evaluationResults, sectionId, comparisonKey)
          : null;
        if (keyedDetail) {
          evalResult = {
            matched: keyedDetail.match,
            score: keyedDetail.score,
            threshold: keyedDetail.threshold,
            reason: keyedDetail.reason,
            expected: keyedDetail.expected_value,
            actual: keyedDetail.actual_value,
            parentPath: keyedDetail.expected_key || '',
            evaluationMethod: keyedDetail.evaluation_method,
            weight: keyedDetail.weight,
          };
        }

        // Fall back to the legacy object-valued match: some details carry the
        // whole object as actual_value with our field as a property.
        if (!evalResult) {
          for (const attr of sectionResult.attributes) {
            if (attr.field_comparison_details && Array.isArray(attr.field_comparison_details)) {
              // Search field_comparison_details for paths that end with our field/path
              for (const detail of attr.field_comparison_details) {
                const expectedKey = detail.expected_key || '';
                // Check if this detail matches our path
                // For nested paths like "checks[0].bankInfo" when looking at "bank" field
                // We check if the actual/expected values contain our field

                // Also extract leaf-level field values from actual_value/expected_value
                if (detail.actual_value && typeof detail.actual_value === 'object') {
                  // Check if our fieldKey is a property in actual_value
                  if (fieldKey in detail.actual_value) {
                    evalResult = {
                      matched: detail.match,
                      score: detail.score,
                      threshold: attr.evaluation_threshold, // Get threshold from parent attribute
                      reason: detail.reason,
                      expected: detail.expected_value?.[fieldKey],
                      actual: detail.actual_value?.[fieldKey],
                      parentPath: expectedKey,
                    };
                    break;
                  }
                }
              }
              if (evalResult) break;
            }
          }
        }
      }
    }

    // Use evaluation result for match status if available, otherwise compare values
    const hasEvalResult = evalResult !== null && evalResult !== undefined;
    const isMatchedFromEval = evalResult ? evalResult.matched : null;
    const valuesMatch = hasEvalResult
      ? isMatchedFromEval
      : !showComparison || baselineValue === null || JSON.stringify(value) === JSON.stringify(baselineValue);
    const hasMismatch = showComparison && baselineValue !== null && !valuesMatch;

    // Extract score, threshold, and reason from evaluation result
    const evalScore = evalResult?.score;
    const _evalThreshold = evalResult?.threshold;
    const evalReason = evalResult?.reason;
    // Per-field comparison method and weight (backend-annotated); only present
    // on path-keyed leaf matches, mirroring the top-level attributes table.
    const evalMethod = evalResult?.evaluationMethod ? String(evalResult.evaluationMethod) : undefined;
    const evalWeight = typeof evalResult?.weight === 'number' ? evalResult.weight : undefined;

    // Determine field type
    let fieldType: string = typeof value;
    if (Array.isArray(value)) {
      fieldType = 'array';
    } else if (value === null || value === undefined) {
      fieldType = 'null';
    }

    const confidenceInfo = getFieldConfidenceInfo(fieldKey, explainabilityInfo, filteredPath, mergedConfig);

    // Determine color and style for confidence display
    let confidenceColor: BoxProps.Color | undefined;
    let confidenceStyle: React.CSSProperties | undefined;
    if (confidenceInfo.hasConfidenceInfo) {
      if (confidenceInfo.displayMode === 'with-threshold') {
        confidenceColor = confidenceInfo.isAboveThreshold ? 'text-status-success' : 'text-status-error';
        confidenceStyle = undefined;
      } else {
        confidenceColor = undefined;
        confidenceStyle = { color: confidenceInfo.textColor };
      }
    }

    // Create label with confidence score if available (legacy support)
    const label = confidence !== undefined ? `${fieldKey} (${formatPercent(confidence, { fractionDigits: 1 })})` : fieldKey;

    // Handle field focus - pass geometry info if available
    // Reaching a field by keyboard has to do what clicking it does. The wrapper
    // used to be the focusable thing, so tabbing to a field both highlighted it
    // and selected its path; now that the wrapper is no longer a control (see
    // below), the input's own focus is the only place that can still happen.
    const handleFocus = () => {
      if (onFieldPathSelect) {
        const selectedPath = buildComparisonKey(path);
        if (selectedPath) onFieldPathSelect(selectedPath);
      }
      if (geometry && onFieldFocus) {
        onFieldFocus(geometry);
      }
    };

    // Handle field click - optimized version
    const handleClick = (event?: { stopPropagation: () => void }) => {
      const clickStart = performance.now();
      logger.debug('🖱️ FIELD CLICK START:', { fieldKey, timestamp: clickStart });

      if (event) {
        event.stopPropagation();
      }

      // Announce the selection before the geometry hunt below, so a field with no
      // bounding box is still selectable (and therefore still linkable).
      if (onFieldPathSelect) {
        const selectedPath = buildComparisonKey(path);
        if (selectedPath) onFieldPathSelect(selectedPath);
      }

      let actualGeometry = geometry;

      // Try to extract geometry from explainabilityInfo if not provided
      if (!actualGeometry && explainabilityInfo && Array.isArray(explainabilityInfo) && explainabilityInfo[0]) {
        const [firstExplainabilityItem] = explainabilityInfo;

        // Try direct field lookup first
        let fieldInfo = firstExplainabilityItem[fieldKey];

        // If not found directly, try to navigate the full path
        if (!fieldInfo) {
          const fullPathParts = [...path, fieldKey];
          let pathFieldInfo = firstExplainabilityItem;

          fullPathParts.forEach((pathPart: string | number) => {
            if (pathFieldInfo && typeof pathFieldInfo === 'object') {
              if (Array.isArray(pathFieldInfo) && !Number.isNaN(parseInt(String(pathPart), 10))) {
                const arrayIndex = parseInt(String(pathPart), 10);
                if (arrayIndex >= 0 && arrayIndex < pathFieldInfo.length) {
                  // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
                  pathFieldInfo = pathFieldInfo[arrayIndex];
                } else {
                  pathFieldInfo = null;
                }
              } else if (pathFieldInfo[pathPart]) {
                // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
                pathFieldInfo = pathFieldInfo[pathPart];
              } else {
                pathFieldInfo = null;
              }
            } else {
              pathFieldInfo = null;
            }
          });

          fieldInfo = pathFieldInfo;
        }

        if (fieldInfo && fieldInfo.geometry && Array.isArray(fieldInfo.geometry) && fieldInfo.geometry[0]) {
          actualGeometry = fieldInfo.geometry[0];
        }
      }

      if (actualGeometry && onFieldFocus) {
        const focusStart = performance.now();
        logger.debug('🎯 FIELD FOCUS START:', { fieldKey, timestamp: focusStart });
        onFieldFocus(actualGeometry);
        const focusEnd = performance.now();
        logger.debug('✅ FIELD FOCUS END:', { fieldKey, duration: `${(focusEnd - focusStart).toFixed(2)}ms` });
      }

      const clickEnd = performance.now();
      logger.debug('🏁 FIELD CLICK END:', { fieldKey, totalDuration: `${(clickEnd - clickStart).toFixed(2)}ms` });
    };

    // Handle field double-click
    const handleDoubleClick = (event: React.SyntheticEvent) => {
      if (event) {
        event.stopPropagation();
      }
      logger.debug('=== FIELD DOUBLE-CLICKED ===');
      logger.debug('Field Key:', fieldKey);
      logger.debug('Geometry Passed:', geometry);

      let actualGeometry = geometry;

      // Try to extract geometry from explainabilityInfo if not provided
      if (!actualGeometry && explainabilityInfo && Array.isArray(explainabilityInfo) && explainabilityInfo[0]) {
        const [firstExplainabilityItem] = explainabilityInfo;
        const fieldInfo = firstExplainabilityItem[fieldKey];

        if (fieldInfo && fieldInfo.geometry && Array.isArray(fieldInfo.geometry) && fieldInfo.geometry[0]) {
          actualGeometry = fieldInfo.geometry[0];
        }
      }

      if (actualGeometry && onFieldDoubleClick) {
        logger.debug('Calling onFieldDoubleClick with geometry:', actualGeometry);
        onFieldDoubleClick(actualGeometry);
      } else {
        logger.debug('No geometry found for field double-click:', fieldKey);
      }
      logger.debug('=== END FIELD DOUBLE-CLICK ===');
    };

    // Check if this specific field has been edited (for visual highlighting)
    // Note: path already INCLUDES the current field key (from recursive calls like path={[...path, key]})
    // So we should NOT add fieldKey again - just filter the path to exclude array indices and structural keys
    const trackingPath = path.filter((p: unknown) => typeof p !== 'number' && p !== undefined && p !== DOCUMENT_DATA_ROOT_KEY);
    const fieldPathStr = trackingPath.join('.');
    // Same path with indices kept, so one edited table row does not speak for the
    // whole column. See the editedFieldPaths prop.
    const exactPathStr = path.filter((p: unknown) => p !== undefined && p !== DOCUMENT_DATA_ROOT_KEY).join('.');
    const isPredictionChanged = editedFieldPaths
      ? (editedFieldPaths as { has: (key: string) => boolean }).has(exactPathStr)
      : predictionChanges.has(fieldPathStr);
    const isBaselineChanged = baselineChanges.has(fieldPathStr);
    const hasLocalEdit = isPredictionChanged || isBaselineChanged;

    // Debug logging for change tracking - only for leaf fields (strings/numbers)
    if ((predictionChanges.size > 0 || baselineChanges.size > 0) && (typeof value === 'string' || typeof value === 'number')) {
      logger.debug('🔍 Change tracking check:', {
        fieldKey,
        path,
        trackingPath,
        fieldPathStr,
        isPredictionChanged,
        isBaselineChanged,
        predictionKeys: [...predictionChanges.keys()],
        fieldType: typeof value,
      });
    }

    // Render based on field type
    switch (fieldType) {
      case 'string':
        return (
          <div
            /* Only a double-click, which is a mouse-only gesture by definition and
               duplicates nothing: every value row below carries its own click
               handler, and the locate control carries the keyboard path. */
            onDoubleClick={handleDoubleClick}
            /* Deliberately not role="button"/tabIndex: this div wraps a FormField
               containing a text input and, in comparison mode, a copy button.
               ARIA forbids interactive descendants of a `button`, and screen
               readers computed the wrapper's name from its own subtree — so every
               field announced as a button named after its label, then again as the
               textbox with the same label. The click handler stays as a mouse
               convenience; keyboard and AT users get the explicit locate control
               below, which works in read-only mode too (where there is no input to
               focus) and is only offered when the field actually has a bounding box
               to show. */
            {...({ 'data-field-path': buildComparisonKey(path) || undefined } as Record<string, string | undefined>)}
            style={{
              cursor: geometry ? 'pointer' : 'default',
              backgroundColor: hasMismatch && !hasLocalEdit ? colorBackgroundStatusWarning : 'transparent',
              padding: '4px',
              borderRadius: '4px',
              borderLeft: hasMismatch && !hasLocalEdit ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
            }}
          >
            <FormField
              label={
                <ExtBox>
                  <SpaceBetween direction="horizontal" size="xs">
                    <span>{fieldKey}:</span>
                    {isPredictionChanged && (
                      <ExtBox color="text-status-info" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.edited} />
                      </ExtBox>
                    )}
                    {isBaselineChanged && !isPredictionChanged && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.baselineEdited} />
                      </ExtBox>
                    )}
                    {hasMismatch && !hasLocalEdit && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.mismatch} />
                      </ExtBox>
                    )}
                    {!hasMismatch && !hasLocalEdit && showComparison && baselineValue !== null && (
                      <ExtBox color="text-status-success" fontSize="body-s">
                        <FormattedMessage {...messages.match} />
                      </ExtBox>
                    )}
                  </SpaceBetween>
                  {/* Suppressed once a human has overwritten the value: the model
                      never produced this text, so its confidence says nothing about
                      it. Leaving it attached decorated hand-typed ground truth with
                      a score of, typically, 100%. */}
                  {confidenceInfo.hasConfidenceInfo && !hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={confidenceColor} style={confidenceStyle}>
                      {confidenceInfo.displayMode === 'with-threshold' ? (
                        <FormattedMessage
                          {...messages.confidenceWithThreshold}
                          values={{
                            confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }),
                            threshold: formatPercent(confidenceInfo.confidenceThreshold ?? 0, { fractionDigits: 1 }),
                          }}
                        />
                      ) : (
                        <FormattedMessage
                          {...messages.confidence}
                          values={{ confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }) }}
                        />
                      )}
                    </ExtBox>
                  )}
                  {confidenceInfo.hasConfidenceInfo && hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      <FormattedMessage {...messages.editedNoConfidence} />
                    </ExtBox>
                  )}
                  {showComparison && evalScore !== undefined && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={hasMismatch ? 'text-status-warning' : 'text-status-success'}>
                      {evalReason ? (
                        <FormattedMessage
                          {...messages.evalScoreWithReason}
                          values={{ score: formatPercent(evalScore, { fractionDigits: 1 }), reason: String(evalReason) }}
                        />
                      ) : (
                        <FormattedMessage {...messages.evalScore} values={{ score: formatPercent(evalScore, { fractionDigits: 1 }) }} />
                      )}
                    </ExtBox>
                  )}
                  {showComparison && (evalMethod || evalWeight !== undefined) && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      {evalMethod && <FormattedMessage {...messages.method} values={{ method: evalMethod }} />}
                      {evalMethod && evalWeight !== undefined && ' · '}
                      {evalWeight !== undefined && (
                        <FormattedMessage {...messages.weight} values={{ weight: formatFixed(evalWeight, 2) }} />
                      )}
                    </ExtBox>
                  )}
                </ExtBox>
              }
            >
              <SpaceBetween size="xxs">
                <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                  <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                    {/* Not "Predicted" once a human has replaced it — the label is a
                        provenance claim, and it was still asserting the model's. */}
                    <ExtBox fontSize="body-s" color="text-body-secondary">
                      {isPredictionChanged ? valueLabel.changed : valueLabel.value}
                    </ExtBox>
                    {isPredictionChanged && (
                      <ExtBox fontSize="body-s" color="text-status-info" fontWeight="bold">
                        ✏️
                      </ExtBox>
                    )}
                    {/* The only visible sign of whether this field can be shown on the
                        page, and the only keyboard-reachable way to ask. The reasoning
                        lives in the component, which all four value branches share. */}
                    <FieldGeometryAffordance
                      fieldKey={fieldKey}
                      value={value}
                      geometry={geometry}
                      geometryAvailable={geometryAvailable}
                      hasFieldData={Boolean(confidenceInfo.hasEntry)}
                      onLocate={handleClick}
                    />
                  </SpaceBetween>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      pointerEvents: isReadOnly ? 'none' : 'auto',
                      borderLeft: isPredictionChanged ? `3px solid ${colorBorderStatusInfo}` : '3px solid transparent',
                      paddingLeft: '4px',
                      backgroundColor: isPredictionChanged ? colorBackgroundStatusInfo : 'transparent',
                      borderRadius: '2px',
                    }}
                  >
                    <div style={{ flex: 1 }}>
                      {isReadOnly ? (
                        <div
                          style={{
                            backgroundColor: colorBackgroundCellShaded,
                            border: `1px solid ${colorBorderDividerDefault}`,
                            borderRadius: '4px',
                            minHeight: '32px',
                            display: 'flex',
                            alignItems: 'center',
                            color: colorTextBodyDefault,
                            padding: '4px 8px',
                            fontSize: '14px',
                          }}
                        >
                          {value || ''}
                        </div>
                      ) : (
                        <Input value={value || ''} onChange={({ detail }) => onChange(detail.value)} onFocus={handleFocus} />
                      )}
                    </div>
                    {!isReadOnly && showComparison && baselineValue !== null && (
                      <Button
                        variant="inline-icon"
                        iconName="arrow-down"
                        ariaLabel={intl.formatMessage(messages.copyPredictedToBaseline)}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (onBaselineChange) {
                            onBaselineChange(value);
                          }
                        }}
                      />
                    )}
                  </div>
                </ExtBox>
                {showComparison && baselineValue !== null && (
                  <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                    <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                      <ExtBox fontSize="body-s" color="text-body-secondary">
                        <FormattedMessage {...messages.expectedBaseline} />
                      </ExtBox>
                      {isBaselineChanged && (
                        <ExtBox fontSize="body-s" color="text-status-warning" fontWeight="bold">
                          ✏️
                        </ExtBox>
                      )}
                    </SpaceBetween>
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '4px',
                        pointerEvents: isReadOnly ? 'none' : 'auto',
                        borderLeft: isBaselineChanged ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
                        paddingLeft: '4px',
                        backgroundColor: isBaselineChanged ? colorBackgroundStatusWarning : 'transparent',
                        borderRadius: '2px',
                      }}
                    >
                      <div style={{ flex: 1 }}>
                        {isReadOnly ? (
                          <div
                            style={{
                              backgroundColor: colorBackgroundCellShaded,
                              border: `1px solid ${colorBorderDividerDefault}`,
                              borderRadius: '4px',
                              minHeight: '32px',
                              display: 'flex',
                              alignItems: 'center',
                              color: colorTextBodyDefault,
                              padding: '4px 8px',
                              fontSize: '14px',
                            }}
                          >
                            {String(baselineValue ?? '')}
                          </div>
                        ) : (
                          <Input
                            value={String(baselineValue ?? '')}
                            onChange={({ detail }) => {
                              if (onBaselineChange) {
                                onBaselineChange(detail.value);
                              }
                            }}
                          />
                        )}
                      </div>
                      {!isReadOnly && (
                        <Button
                          variant="inline-icon"
                          iconName="arrow-up"
                          ariaLabel={intl.formatMessage(messages.copyBaselineToPredicted)}
                          onClick={(e) => {
                            e.stopPropagation();
                            onChange(baselineValue);
                          }}
                        />
                      )}
                    </div>
                  </ExtBox>
                )}
              </SpaceBetween>
            </FormField>
          </div>
        );

      case 'number':
        return (
          <div
            /* Only a double-click, which is a mouse-only gesture by definition and
               duplicates nothing: every value row below carries its own click
               handler, and the locate control carries the keyboard path. */
            onDoubleClick={handleDoubleClick}
            /* See the note on the string case: not a button, because it contains one. */
            {...({ 'data-field-path': buildComparisonKey(path) || undefined } as Record<string, string | undefined>)}
            style={{
              cursor: geometry ? 'pointer' : 'default',
              backgroundColor: hasMismatch && !hasLocalEdit ? colorBackgroundStatusWarning : 'transparent',
              padding: '4px',
              borderRadius: '4px',
              borderLeft: hasMismatch && !hasLocalEdit ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
            }}
          >
            <FormField
              label={
                <ExtBox>
                  <SpaceBetween direction="horizontal" size="xs">
                    <span>{fieldKey}:</span>
                    {isPredictionChanged && (
                      <ExtBox color="text-status-info" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.edited} />
                      </ExtBox>
                    )}
                    {isBaselineChanged && !isPredictionChanged && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.baselineEdited} />
                      </ExtBox>
                    )}
                    {hasMismatch && !hasLocalEdit && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.mismatch} />
                      </ExtBox>
                    )}
                    {!hasMismatch && !hasLocalEdit && showComparison && baselineValue !== null && (
                      <ExtBox color="text-status-success" fontSize="body-s">
                        <FormattedMessage {...messages.match} />
                      </ExtBox>
                    )}
                  </SpaceBetween>
                  {/* Suppressed once a human has overwritten the value: the model
                      never produced this text, so its confidence says nothing about
                      it. Leaving it attached decorated hand-typed ground truth with
                      a score of, typically, 100%. */}
                  {confidenceInfo.hasConfidenceInfo && !hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={confidenceColor} style={confidenceStyle}>
                      {confidenceInfo.displayMode === 'with-threshold' ? (
                        <FormattedMessage
                          {...messages.confidenceWithThreshold}
                          values={{
                            confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }),
                            threshold: formatPercent(confidenceInfo.confidenceThreshold ?? 0, { fractionDigits: 1 }),
                          }}
                        />
                      ) : (
                        <FormattedMessage
                          {...messages.confidence}
                          values={{ confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }) }}
                        />
                      )}
                    </ExtBox>
                  )}
                  {confidenceInfo.hasConfidenceInfo && hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      <FormattedMessage {...messages.editedNoConfidence} />
                    </ExtBox>
                  )}
                  {showComparison && evalScore !== undefined && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={hasMismatch ? 'text-status-warning' : 'text-status-success'}>
                      {evalReason ? (
                        <FormattedMessage
                          {...messages.evalScoreWithReason}
                          values={{ score: formatPercent(evalScore, { fractionDigits: 1 }), reason: String(evalReason) }}
                        />
                      ) : (
                        <FormattedMessage {...messages.evalScore} values={{ score: formatPercent(evalScore, { fractionDigits: 1 }) }} />
                      )}
                    </ExtBox>
                  )}
                  {showComparison && (evalMethod || evalWeight !== undefined) && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      {evalMethod && <FormattedMessage {...messages.method} values={{ method: evalMethod }} />}
                      {evalMethod && evalWeight !== undefined && ' · '}
                      {evalWeight !== undefined && (
                        <FormattedMessage {...messages.weight} values={{ weight: formatFixed(evalWeight, 2) }} />
                      )}
                    </ExtBox>
                  )}
                </ExtBox>
              }
            >
              <SpaceBetween size="xxs">
                <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                  <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                    {/* Not "Predicted" once a human has replaced it — the label is a
                        provenance claim, and it was still asserting the model's. */}
                    <ExtBox fontSize="body-s" color="text-body-secondary">
                      {isPredictionChanged ? valueLabel.changed : valueLabel.value}
                    </ExtBox>
                    {isPredictionChanged && (
                      <ExtBox fontSize="body-s" color="text-status-info" fontWeight="bold">
                        ✏️
                      </ExtBox>
                    )}
                    {/* The only visible sign of whether this field can be shown on the
                        page, and the only keyboard-reachable way to ask. The reasoning
                        lives in the component, which all four value branches share. */}
                    <FieldGeometryAffordance
                      fieldKey={fieldKey}
                      value={value}
                      geometry={geometry}
                      geometryAvailable={geometryAvailable}
                      hasFieldData={Boolean(confidenceInfo.hasEntry)}
                      onLocate={handleClick}
                    />
                  </SpaceBetween>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      pointerEvents: isReadOnly ? 'none' : 'auto',
                      borderLeft: isPredictionChanged ? `3px solid ${colorBorderStatusInfo}` : '3px solid transparent',
                      paddingLeft: '4px',
                      backgroundColor: isPredictionChanged ? colorBackgroundStatusInfo : 'transparent',
                      borderRadius: '2px',
                    }}
                  >
                    <div style={{ flex: 1 }}>
                      {isReadOnly ? (
                        <div
                          style={{
                            backgroundColor: colorBackgroundCellShaded,
                            border: `1px solid ${colorBorderDividerDefault}`,
                            borderRadius: '4px',
                            minHeight: '32px',
                            display: 'flex',
                            alignItems: 'center',
                            color: colorTextBodyDefault,
                            padding: '4px 8px',
                            fontSize: '14px',
                          }}
                        >
                          {String(value)}
                        </div>
                      ) : (
                        <Input
                          type="number"
                          value={String(value)}
                          onChange={({ detail }) => {
                            const numValue = Number(detail.value);
                            onChange(Number.isNaN(numValue) ? 0 : numValue);
                          }}
                          onFocus={handleFocus}
                        />
                      )}
                    </div>
                    {!isReadOnly && showComparison && baselineValue !== null && (
                      <Button
                        variant="inline-icon"
                        iconName="arrow-down"
                        ariaLabel={intl.formatMessage(messages.copyPredictedToBaseline)}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (onBaselineChange) {
                            onBaselineChange(value);
                          }
                        }}
                      />
                    )}
                  </div>
                </ExtBox>
                {showComparison && baselineValue !== null && (
                  <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                    <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                      <ExtBox fontSize="body-s" color="text-body-secondary">
                        <FormattedMessage {...messages.expectedBaseline} />
                      </ExtBox>
                      {isBaselineChanged && (
                        <ExtBox fontSize="body-s" color="text-status-warning" fontWeight="bold">
                          ✏️
                        </ExtBox>
                      )}
                    </SpaceBetween>
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '4px',
                        pointerEvents: isReadOnly ? 'none' : 'auto',
                        borderLeft: isBaselineChanged ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
                        paddingLeft: '4px',
                        backgroundColor: isBaselineChanged ? colorBackgroundStatusWarning : 'transparent',
                        borderRadius: '2px',
                      }}
                    >
                      <div style={{ flex: 1 }}>
                        {isReadOnly ? (
                          <div
                            style={{
                              backgroundColor: colorBackgroundCellShaded,
                              border: `1px solid ${colorBorderDividerDefault}`,
                              borderRadius: '4px',
                              minHeight: '32px',
                              display: 'flex',
                              alignItems: 'center',
                              color: colorTextBodyDefault,
                              padding: '4px 8px',
                              fontSize: '14px',
                            }}
                          >
                            {String(baselineValue ?? '')}
                          </div>
                        ) : (
                          <Input
                            type="number"
                            value={String(baselineValue ?? '')}
                            onChange={({ detail }) => {
                              if (onBaselineChange) {
                                const numValue = Number(detail.value);
                                onBaselineChange(Number.isNaN(numValue) ? 0 : numValue);
                              }
                            }}
                          />
                        )}
                      </div>
                      {!isReadOnly && (
                        <Button
                          variant="inline-icon"
                          iconName="arrow-up"
                          ariaLabel={intl.formatMessage(messages.copyBaselineToPredicted)}
                          onClick={(e) => {
                            e.stopPropagation();
                            onChange(baselineValue);
                          }}
                        />
                      )}
                    </div>
                  </ExtBox>
                )}
              </SpaceBetween>
            </FormField>
          </div>
        );

      case 'boolean':
        return (
          <div
            /* Only a double-click, which is a mouse-only gesture by definition and
               duplicates nothing: every value row below carries its own click
               handler, and the locate control carries the keyboard path. */
            onDoubleClick={handleDoubleClick}
            /* See the note on the string case: not a button, because it contains one. */
            {...({ 'data-field-path': buildComparisonKey(path) || undefined } as Record<string, string | undefined>)}
            style={{
              cursor: geometry ? 'pointer' : 'default',
              backgroundColor: hasMismatch && !hasLocalEdit ? colorBackgroundStatusWarning : 'transparent',
              padding: '4px',
              borderRadius: '4px',
              borderLeft: hasMismatch && !hasLocalEdit ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
            }}
          >
            <FormField
              label={
                <ExtBox>
                  <SpaceBetween direction="horizontal" size="xs">
                    <span>{fieldKey}:</span>
                    {isPredictionChanged && (
                      <ExtBox color="text-status-info" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.edited} />
                      </ExtBox>
                    )}
                    {isBaselineChanged && !isPredictionChanged && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.baselineEdited} />
                      </ExtBox>
                    )}
                    {hasMismatch && !hasLocalEdit && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.mismatch} />
                      </ExtBox>
                    )}
                    {!hasMismatch && !hasLocalEdit && showComparison && baselineValue !== null && (
                      <ExtBox color="text-status-success" fontSize="body-s">
                        <FormattedMessage {...messages.match} />
                      </ExtBox>
                    )}
                  </SpaceBetween>
                  {/* Suppressed once a human has overwritten the value: the model
                      never produced this text, so its confidence says nothing about
                      it. Leaving it attached decorated hand-typed ground truth with
                      a score of, typically, 100%. */}
                  {confidenceInfo.hasConfidenceInfo && !hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={confidenceColor} style={confidenceStyle}>
                      {confidenceInfo.displayMode === 'with-threshold' ? (
                        <FormattedMessage
                          {...messages.confidenceWithThreshold}
                          values={{
                            confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }),
                            threshold: formatPercent(confidenceInfo.confidenceThreshold ?? 0, { fractionDigits: 1 }),
                          }}
                        />
                      ) : (
                        <FormattedMessage
                          {...messages.confidence}
                          values={{ confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }) }}
                        />
                      )}
                    </ExtBox>
                  )}
                  {confidenceInfo.hasConfidenceInfo && hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      <FormattedMessage {...messages.editedNoConfidence} />
                    </ExtBox>
                  )}
                  {showComparison && evalScore !== undefined && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={hasMismatch ? 'text-status-warning' : 'text-status-success'}>
                      {evalReason ? (
                        <FormattedMessage
                          {...messages.evalScoreWithReason}
                          values={{ score: formatPercent(evalScore, { fractionDigits: 1 }), reason: String(evalReason) }}
                        />
                      ) : (
                        <FormattedMessage {...messages.evalScore} values={{ score: formatPercent(evalScore, { fractionDigits: 1 }) }} />
                      )}
                    </ExtBox>
                  )}
                  {showComparison && (evalMethod || evalWeight !== undefined) && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      {evalMethod && <FormattedMessage {...messages.method} values={{ method: evalMethod }} />}
                      {evalMethod && evalWeight !== undefined && ' · '}
                      {evalWeight !== undefined && (
                        <FormattedMessage {...messages.weight} values={{ weight: formatFixed(evalWeight, 2) }} />
                      )}
                    </ExtBox>
                  )}
                </ExtBox>
              }
            >
              <SpaceBetween size="xxs">
                <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                  <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                    {/* Not "Predicted" once a human has replaced it — the label is a
                        provenance claim, and it was still asserting the model's. */}
                    <ExtBox fontSize="body-s" color="text-body-secondary">
                      {isPredictionChanged ? valueLabel.changed : valueLabel.value}
                    </ExtBox>
                    {isPredictionChanged && (
                      <ExtBox fontSize="body-s" color="text-status-info" fontWeight="bold">
                        ✏️
                      </ExtBox>
                    )}
                    {/* The only visible sign of whether this field can be shown on the
                        page, and the only keyboard-reachable way to ask. The reasoning
                        lives in the component, which all four value branches share. */}
                    <FieldGeometryAffordance
                      fieldKey={fieldKey}
                      value={value}
                      geometry={geometry}
                      geometryAvailable={geometryAvailable}
                      hasFieldData={Boolean(confidenceInfo.hasEntry)}
                      onLocate={handleClick}
                    />
                  </SpaceBetween>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      pointerEvents: isReadOnly ? 'none' : 'auto',
                      borderLeft: isPredictionChanged ? `3px solid ${colorBorderStatusInfo}` : '3px solid transparent',
                      paddingLeft: '4px',
                      backgroundColor: isPredictionChanged ? colorBackgroundStatusInfo : 'transparent',
                      borderRadius: '2px',
                    }}
                  >
                    <div style={{ flex: 1 }}>
                      {isReadOnly ? (
                        <div
                          style={{
                            backgroundColor: colorBackgroundCellShaded,
                            border: `1px solid ${colorBorderDividerDefault}`,
                            borderRadius: '4px',
                            minHeight: '32px',
                            display: 'flex',
                            alignItems: 'center',
                            color: colorTextBodyDefault,
                            padding: '4px 8px',
                            fontSize: '14px',
                          }}
                        >
                          {String(value)}
                        </div>
                      ) : (
                        <Checkbox checked={Boolean(value)} onChange={({ detail }) => onChange(detail.checked)} onFocus={handleFocus}>
                          {String(value)}
                        </Checkbox>
                      )}
                    </div>
                    {!isReadOnly && showComparison && baselineValue !== null && (
                      <Button
                        variant="inline-icon"
                        iconName="arrow-down"
                        ariaLabel={intl.formatMessage(messages.copyPredictedToBaseline)}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (onBaselineChange) {
                            onBaselineChange(value);
                          }
                        }}
                      />
                    )}
                  </div>
                </ExtBox>
                {showComparison && baselineValue !== null && (
                  <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                    <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                      <ExtBox fontSize="body-s" color="text-body-secondary">
                        <FormattedMessage {...messages.expectedBaseline} />
                      </ExtBox>
                      {isBaselineChanged && (
                        <ExtBox fontSize="body-s" color="text-status-warning" fontWeight="bold">
                          ✏️
                        </ExtBox>
                      )}
                    </SpaceBetween>
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '4px',
                        pointerEvents: isReadOnly ? 'none' : 'auto',
                        borderLeft: isBaselineChanged ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
                        paddingLeft: '4px',
                        backgroundColor: isBaselineChanged ? colorBackgroundStatusWarning : 'transparent',
                        borderRadius: '2px',
                      }}
                    >
                      <div style={{ flex: 1 }}>
                        {isReadOnly ? (
                          <div
                            style={{
                              backgroundColor: colorBackgroundCellShaded,
                              border: `1px solid ${colorBorderDividerDefault}`,
                              borderRadius: '4px',
                              minHeight: '32px',
                              display: 'flex',
                              alignItems: 'center',
                              color: colorTextBodyDefault,
                              padding: '4px 8px',
                              fontSize: '14px',
                            }}
                          >
                            {String(baselineValue ?? '')}
                          </div>
                        ) : (
                          <Checkbox
                            checked={Boolean(baselineValue)}
                            onChange={({ detail }) => {
                              if (onBaselineChange) {
                                onBaselineChange(detail.checked);
                              }
                            }}
                          >
                            {String(baselineValue ?? '')}
                          </Checkbox>
                        )}
                      </div>
                      {!isReadOnly && (
                        <Button
                          variant="inline-icon"
                          iconName="arrow-up"
                          ariaLabel={intl.formatMessage(messages.copyBaselineToPredicted)}
                          onClick={(e) => {
                            e.stopPropagation();
                            onChange(baselineValue);
                          }}
                        />
                      )}
                    </div>
                  </ExtBox>
                )}
              </SpaceBetween>
            </FormField>
          </div>
        );

      case 'object': {
        if (value === null) {
          return (
            <FormField label={label}>
              <div
                style={{
                  backgroundColor: colorBackgroundCellShaded,
                  border: `1px solid ${colorBorderDividerDefault}`,
                  borderRadius: '4px',
                  minHeight: '32px',
                  display: 'flex',
                  alignItems: 'center',
                  fontStyle: 'italic',
                  color: colorTextEmpty,
                  padding: '4px 8px',
                  fontSize: '14px',
                }}
              >
                null
              </div>
            </FormField>
          );
        }

        // Add field, where the class schema declares fields this object does not hold.
        const objectMissing = structure ? missingFields(structure.schema, path, value) : [];
        // Look for group-level eval result (e.g., for bankInfo, personalInfo)
        let groupEvalResult = null;
        if (showComparison && evaluationResults?.section_results) {
          let sectionResult = evaluationResults.section_results.find(
            (sr: Record<string, unknown>) => String(sr.section_id) === String(sectionId),
          );
          if (!sectionResult && evaluationResults.section_results.length === 1) {
            sectionResult = evaluationResults.section_results[0];
          }
          if (sectionResult?.attributes?.length > 0) {
            for (const attr of sectionResult.attributes) {
              if (attr.field_comparison_details) {
                // Find detail that matches this object path (e.g., checks[0].bankInfo)
                const detail = attr.field_comparison_details.find((d: Record<string, unknown>) => {
                  const key = String(d.expected_key || '');
                  // Check if the detail's expected_key ends with our fieldKey
                  return key.endsWith(`.${fieldKey}`) || key === fieldKey;
                });
                if (detail) {
                  groupEvalResult = {
                    matched: detail.match,
                    score: detail.score,
                    reason: detail.reason,
                  };
                  break;
                }
              }
            }
          }
        }

        return (
          <ExtBox
            padding="xs"
            style={{
              backgroundColor: groupEvalResult && !groupEvalResult.matched ? colorBackgroundStatusWarning : 'transparent',
              borderRadius: '4px',
            }}
          >
            <ExtBox fontSize="body-m" fontWeight="bold" padding="xxxs" onFocus={handleFocus}>
              <SpaceBetween direction="horizontal" size="xs">
                {onToggleCollapse && (
                  <span
                    onClick={() => onToggleCollapse(pathKey)}
                    onKeyDown={(e) => e.key === 'Enter' && onToggleCollapse(pathKey)}
                    role="button"
                    tabIndex={0}
                    style={{ cursor: 'pointer', userSelect: 'none' }}
                  >
                    {isCollapsed ? '▶' : '▼'}
                  </span>
                )}
                <span>{path.length === 0 ? <FormattedMessage {...messages.rootHeading} /> : label}</span>
                {groupEvalResult && !groupEvalResult.matched && (
                  <ExtBox color="text-status-warning" fontSize="body-s">
                    ⚠
                  </ExtBox>
                )}
                {groupEvalResult && groupEvalResult.matched && showComparison && (
                  <ExtBox color="text-status-success" fontSize="body-s">
                    ✓
                  </ExtBox>
                )}
              </SpaceBetween>
              {showComparison && groupEvalResult && (
                <ExtBox fontSize="body-s" color={groupEvalResult.matched ? 'text-status-success' : 'text-status-warning'}>
                  {groupEvalResult.reason ? (
                    <FormattedMessage
                      {...messages.groupScoreWithReason}
                      values={{
                        score: formatPercent(groupEvalResult.score, { fractionDigits: 1 }),
                        reason: String(groupEvalResult.reason),
                      }}
                    />
                  ) : (
                    <FormattedMessage
                      {...messages.groupScore}
                      values={{ score: formatPercent(groupEvalResult.score, { fractionDigits: 1 }) }}
                    />
                  )}
                </ExtBox>
              )}
              {/* How much of this section has bounding boxes, at the root only.
                  Stated up front because the alternative is learning it by clicking:
                  the per-field controls answer for one field each, and a reader
                  wanting to know what to expect had to hover every row.

                  Rendered whenever the section displays at least one field, and
                  gated on that rather than on anything being recorded: "0 of 10" is
                  the informative answer where nothing was, and only "0 of 0" — a
                  section with no fields to describe — is worth withholding. */}
              {path.length === 0 && coverage.total > 0 && (
                <ExtBox fontSize="body-s" color="text-body-secondary">
                  {/* Always the count, and never a claim about the document: a
                      packet section can come back with no boxes while its siblings
                      have them, so only the section this line captions can be
                      spoken for. `0 of 13 fields have a bounding box` says that
                      much and attributes no cause. */}
                  {/* "in this section" once a filter is on, because the count is of
                      the section and the rows are a subset of it. Without that the
                      caption reads as a statement about what is on screen, and
                      "6 of 10" above two rows is the same two-facts-no-way-to-choose
                      problem this caption exists to remove. */}
                  {filterMode !== 'none' ? (
                    <FormattedMessage {...messages.coverageInSection} values={{ located: coverage.located, total: coverage.total }} />
                  ) : (
                    <FormattedMessage {...messages.coverage} values={{ located: coverage.located, total: coverage.total }} />
                  )}
                  {/* Whether any field without a box holds a value. Most fields
                      without one are empty, which is the common case and needs no
                      looking into; a value with no box is the one a reader asks
                      about, and on a long section it is a handful of rows among
                      hundreds. A count rather than a cause, for the reason below.
                      Not for a section with no assessment data at all, where nothing
                      was ever looked for, nor for one with no box anywhere, where
                      every row gives the section-wide cause: in both, every value
                      would be counted for one reason the whole section shares. */}
                  {Boolean(explainabilityInfo) && geometryAvailable && coverage.located < coverage.total && (
                    <div>
                      {/* Scoped to the section under a filter, like the line above:
                          the counted field may be one the filter hides. */}
                      <FormattedMessage
                        {...(filterMode !== 'none' ? messages.coverageUnlocatedValuesInSection : messages.coverageUnlocatedValues)}
                        values={{ count: coverage.unlocatedWithValue }}
                      />
                    </div>
                  )}
                  {/* No clause naming the causes. There are four of them, only one
                      applies to any given row, and which one requires that row's own
                      entry and value — so a line about the section can only list
                      them all or guess. Each row's control names its own cause,
                      which is where the distinction can be made correctly. */}
                </ExtBox>
              )}
            </ExtBox>
            {!isCollapsed && (
              <ExtBox padding={{ left: 'l' }}>
                <SpaceBetween size="xs">
                  {Object.entries(value).map(([key, val]) => {
                    // Get confidence and geometry for this field from explainability_info
                    let fieldConfidence;
                    let fieldGeometry;

                    // Try to get from explainability_info if available
                    if (explainabilityInfo && Array.isArray(explainabilityInfo)) {
                      // Handle nested structure like explainabilityInfo[0].NAME_DETAILS.LAST_NAME
                      const currentPath = [...path, key];
                      const [firstExplainabilityItem] = explainabilityInfo;
                       
                      let fieldInfo = firstExplainabilityItem;

                      // Navigate through the path to find the field info
                      let pathFieldInfo = fieldInfo;
                      currentPath.forEach((pathPart: string | number) => {
                        if (pathFieldInfo && typeof pathFieldInfo === 'object' && (pathFieldInfo as Record<string, unknown>)[pathPart as string]) {
                          // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
                          pathFieldInfo = pathFieldInfo[pathPart];
                        } else {
                          pathFieldInfo = null;
                        }
                      });
                      fieldInfo = pathFieldInfo;

                      if (fieldInfo) {
                        fieldConfidence = fieldInfo.confidence;

                        // Extract geometry - handle both direct geometry and geometry arrays
                        if (fieldInfo.geometry && Array.isArray(fieldInfo.geometry) && fieldInfo.geometry.length > 0) {
                          const geomData = fieldInfo.geometry[0];
                          if (geomData.boundingBox && geomData.page !== undefined) {
                            fieldGeometry = {
                              boundingBox: geomData.boundingBox,
                              page: geomData.page,
                              vertices: geomData.vertices,
                            };
                          }
                        }
                      }
                    }

                    // Get baseline value for this nested field
                    const nestedBaselineValue =
                      showComparison && baselineValue !== null && typeof baselineValue === 'object' ? baselineValue[key] : null;

                    return (
                      <FormFieldRenderer
                        key={`obj-${fieldKey}-${path.join('.')}-${key}`}
                        fieldKey={key}
                        value={val}
                        onChange={(newVal: unknown) => {
                          if (!isReadOnly) {
                            const newObj = { ...value };
                            newObj[key] = newVal;
                            onChange(newObj);
                          }
                        }}
                        onBaselineChange={
                          onBaselineChange
                            ? (newVal: unknown) => {
                                if (!isReadOnly && baselineValue) {
                                  const newObj = { ...baselineValue };
                                  newObj[key] = newVal;
                                  onBaselineChange(newObj);
                                }
                              }
                            : undefined
                        }
                        isReadOnly={isReadOnly}
                        confidence={fieldConfidence}
                        geometry={fieldGeometry}
                        onFieldFocus={onFieldFocus}
                        onFieldPathSelect={onFieldPathSelect}
                        onFieldDoubleClick={onFieldDoubleClick}
                        path={[...path, key]}
                        explainabilityInfo={explainabilityInfo}
                        mergedConfig={mergedConfig}
                        baselineValue={nestedBaselineValue}
                        showComparison={showComparison}
                        evaluationResults={evaluationResults}
                        sectionId={sectionId}
                        collapsedPaths={collapsedPaths}
                        onToggleCollapse={onToggleCollapse}
                        filterMode={filterMode}
                        displayPath={[...displayPath, fieldKey]}
                        predictionChanges={predictionChanges}
                        editedFieldPaths={editedFieldPaths}
                        baselineChanges={baselineChanges}
                        valueLabel={valueLabel}
                        structureEditing={structureEditing}
                      />
                    );
                  })}
                  {objectMissing.length > 0 && structure && (
                    <Box>
                      <ButtonDropdown
                        ariaLabel={intl.formatMessage(messages.addFieldAriaLabel, {
                          label: path.length === 0 ? intl.formatMessage(messages.rootHeading) : buildComparisonKey(path) || fieldKey,
                        })}
                        items={objectMissing.map((name) => ({ id: name, text: name }))}
                        onItemClick={({ detail }) => structure.addField(path, detail.id)}
                        expandToViewport
                      >
                        <FormattedMessage {...messages.addField} />
                      </ButtonDropdown>
                    </Box>
                  )}
                </SpaceBetween>
              </ExtBox>
            )}
          </ExtBox>
        );
      }

      case 'null': {
        // An empty group or list the class schema describes is filled in from it.
        const nullFill = structure ? nullFillKind(structure.schema, path) : null;
        // The section's own fields are named as their heading reads, in the user's language.
        const nullFillLabel = path.length === 0 ? intl.formatMessage(messages.rootHeading) : buildComparisonKey(path) || fieldKey;
        // Handle null values - make them editable like other field types
        return (
          <div
            /* Only a double-click, which is a mouse-only gesture by definition and
               duplicates nothing: every value row below carries its own click
               handler, and the locate control carries the keyboard path. */
            onDoubleClick={handleDoubleClick}
            /* Deliberately not role="button"/tabIndex: this div wraps a FormField
               containing a text input and, in comparison mode, a copy button.
               ARIA forbids interactive descendants of a `button`, and screen
               readers computed the wrapper's name from its own subtree — so every
               field announced as a button named after its label, then again as the
               textbox with the same label. The click handler stays as a mouse
               convenience; keyboard and AT users get the explicit locate control
               below, which works in read-only mode too (where there is no input to
               focus) and is only offered when the field actually has a bounding box
               to show. */
            {...({ 'data-field-path': buildComparisonKey(path) || undefined } as Record<string, string | undefined>)}
            style={{
              cursor: geometry ? 'pointer' : 'default',
              backgroundColor: hasMismatch && !hasLocalEdit ? colorBackgroundStatusWarning : 'transparent',
              padding: '4px',
              borderRadius: '4px',
              borderLeft: hasMismatch && !hasLocalEdit ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
            }}
          >
            <FormField
              label={
                <ExtBox>
                  <SpaceBetween direction="horizontal" size="xs">
                    <span>{fieldKey}:</span>
                    {isPredictionChanged && (
                      <ExtBox color="text-status-info" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.edited} />
                      </ExtBox>
                    )}
                    {isBaselineChanged && !isPredictionChanged && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.baselineEdited} />
                      </ExtBox>
                    )}
                    {hasMismatch && !hasLocalEdit && (
                      <ExtBox color="text-status-warning" fontSize="body-s" fontWeight="bold">
                        <FormattedMessage {...messages.mismatch} />
                      </ExtBox>
                    )}
                    {!hasMismatch && !hasLocalEdit && showComparison && baselineValue !== null && (
                      <ExtBox color="text-status-success" fontSize="body-s">
                        <FormattedMessage {...messages.match} />
                      </ExtBox>
                    )}
                  </SpaceBetween>
                  {/* Suppressed once a human has overwritten the value: the model
                      never produced this text, so its confidence says nothing about
                      it. Leaving it attached decorated hand-typed ground truth with
                      a score of, typically, 100%. */}
                  {confidenceInfo.hasConfidenceInfo && !hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={confidenceColor} style={confidenceStyle}>
                      {confidenceInfo.displayMode === 'with-threshold' ? (
                        <FormattedMessage
                          {...messages.confidenceWithThreshold}
                          values={{
                            confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }),
                            threshold: formatPercent(confidenceInfo.confidenceThreshold ?? 0, { fractionDigits: 1 }),
                          }}
                        />
                      ) : (
                        <FormattedMessage
                          {...messages.confidence}
                          values={{ confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }) }}
                        />
                      )}
                    </ExtBox>
                  )}
                  {confidenceInfo.hasConfidenceInfo && hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      <FormattedMessage {...messages.editedNoConfidence} />
                    </ExtBox>
                  )}
                  {showComparison && evalScore !== undefined && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={hasMismatch ? 'text-status-warning' : 'text-status-success'}>
                      {evalReason ? (
                        <FormattedMessage
                          {...messages.evalScoreWithReason}
                          values={{ score: formatPercent(evalScore, { fractionDigits: 1 }), reason: String(evalReason) }}
                        />
                      ) : (
                        <FormattedMessage {...messages.evalScore} values={{ score: formatPercent(evalScore, { fractionDigits: 1 }) }} />
                      )}
                    </ExtBox>
                  )}
                  {showComparison && (evalMethod || evalWeight !== undefined) && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      {evalMethod && <FormattedMessage {...messages.method} values={{ method: evalMethod }} />}
                      {evalMethod && evalWeight !== undefined && ' · '}
                      {evalWeight !== undefined && (
                        <FormattedMessage {...messages.weight} values={{ weight: formatFixed(evalWeight, 2) }} />
                      )}
                    </ExtBox>
                  )}
                </ExtBox>
              }
            >
              <SpaceBetween size="xxs">
                <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                  <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                    {/* Not "Predicted" once a human has replaced it — the label is a
                        provenance claim, and it was still asserting the model's. */}
                    <ExtBox fontSize="body-s" color="text-body-secondary">
                      {isPredictionChanged ? valueLabel.changed : valueLabel.value}
                    </ExtBox>
                    {isPredictionChanged && (
                      <ExtBox fontSize="body-s" color="text-status-info" fontWeight="bold">
                        ✏️
                      </ExtBox>
                    )}
                    {/* The only visible sign of whether this field can be shown on the
                        page, and the only keyboard-reachable way to ask. The reasoning
                        lives in the component, which all four value branches share. */}
                    <FieldGeometryAffordance
                      fieldKey={fieldKey}
                      value={value}
                      geometry={geometry}
                      geometryAvailable={geometryAvailable}
                      hasFieldData={Boolean(confidenceInfo.hasEntry)}
                      onLocate={handleClick}
                    />
                  </SpaceBetween>
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: '4px',
                      pointerEvents: isReadOnly ? 'none' : 'auto',
                      borderLeft: isPredictionChanged ? `3px solid ${colorBorderStatusInfo}` : '3px solid transparent',
                      paddingLeft: '4px',
                      backgroundColor: isPredictionChanged ? colorBackgroundStatusInfo : 'transparent',
                      borderRadius: '2px',
                    }}
                  >
                    <div style={{ flex: 1 }}>
                      {isReadOnly ? (
                        <div
                          style={{
                            backgroundColor: colorBackgroundCellShaded,
                            border: `1px solid ${colorBorderDividerDefault}`,
                            borderRadius: '4px',
                            minHeight: '32px',
                            display: 'flex',
                            alignItems: 'center',
                            fontStyle: 'italic',
                            color: colorTextEmpty,
                            padding: '4px 8px',
                            fontSize: '14px',
                          }}
                        >
                          null
                        </div>
                      ) : (
                        nullFill && structure ? (
                          /* An empty group or list the schema describes: typing into it
                             would store a string where the schema has fields or items. */
                          <Button
                            iconName="add-plus"
                            ariaLabel={
                              nullFill === 'list'
                                ? intl.formatMessage(messages.addItemAriaLabel, { label: nullFillLabel })
                                : intl.formatMessage(messages.fillFieldsAriaLabel, { label: nullFillLabel })
                            }
                            onClick={() => structure.fill(path)}
                          >
                            <FormattedMessage {...(nullFill === 'list' ? messages.addItem : messages.fillFields)} />
                          </Button>
                        ) : (
                          <Input
                            value=""
                            onChange={({ detail }) => {
                              // Convert empty string back to null, otherwise use the entered value
                              onChange(detail.value === '' ? null : detail.value);
                            }}
                            onFocus={handleFocus}
                            placeholder={intl.formatMessage(messages.nullPlaceholder)}
                          />
                        )
                      )}
                    </div>
                    {!isReadOnly && showComparison && (
                      <Button
                        variant="inline-icon"
                        iconName="arrow-down"
                        ariaLabel={intl.formatMessage(messages.copyPredictedToBaseline)}
                        onClick={(e) => {
                          e.stopPropagation();
                          if (onBaselineChange) {
                            onBaselineChange(value);
                          }
                        }}
                      />
                    )}
                  </div>
                </ExtBox>
                {showComparison && (
                  <ExtBox onClick={handleClick} style={{ cursor: 'pointer' }}>
                    <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
                      <ExtBox fontSize="body-s" color="text-body-secondary">
                        <FormattedMessage {...messages.expectedBaseline} />
                      </ExtBox>
                      {isBaselineChanged && (
                        <ExtBox fontSize="body-s" color="text-status-warning" fontWeight="bold">
                          ✏️
                        </ExtBox>
                      )}
                    </SpaceBetween>
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '4px',
                        pointerEvents: isReadOnly ? 'none' : 'auto',
                        borderLeft: isBaselineChanged ? `3px solid ${colorBorderStatusWarning}` : '3px solid transparent',
                        paddingLeft: '4px',
                        backgroundColor: isBaselineChanged ? colorBackgroundStatusWarning : 'transparent',
                        borderRadius: '2px',
                      }}
                    >
                      <div style={{ flex: 1 }}>
                        {isReadOnly ? (
                          <div
                            style={{
                              backgroundColor: colorBackgroundCellShaded,
                              border: `1px solid ${colorBorderDividerDefault}`,
                              borderRadius: '4px',
                              minHeight: '32px',
                              display: 'flex',
                              alignItems: 'center',
                              fontStyle: baselineValue === null ? 'italic' : 'normal',
                              color: baselineValue === null ? colorTextEmpty : colorTextBodyDefault,
                              padding: '4px 8px',
                              fontSize: '14px',
                            }}
                          >
                            {baselineValue === null ? 'null' : String(baselineValue)}
                          </div>
                        ) : (
                          <Input
                            value={baselineValue === null ? '' : String(baselineValue)}
                            onChange={({ detail }) => {
                              if (onBaselineChange) {
                                // Convert empty string back to null, otherwise use the entered value
                                onBaselineChange(detail.value === '' ? null : detail.value);
                              }
                            }}
                            placeholder={baselineValue === null ? intl.formatMessage(messages.nullPlaceholder) : undefined}
                          />
                        )}
                      </div>
                      {!isReadOnly && (
                        <Button
                          variant="inline-icon"
                          iconName="arrow-up"
                          ariaLabel={intl.formatMessage(messages.copyBaselineToPredicted)}
                          onClick={(e) => {
                            e.stopPropagation();
                            onChange(baselineValue);
                          }}
                        />
                      )}
                    </div>
                  </ExtBox>
                )}
              </SpaceBetween>
            </FormField>
          </div>
        );
      }

      case 'array': {
        // Add item and remove item, where the class schema describes this list's items.
        const listEdit = structure ? listEditing(structure.schema, path, value.length) : null;
        const listKey = buildComparisonKey(path) || STRUCTURE_ROOT_KEY;
        // The list's full path (Groups[1].Items), so two lists of one name in different
        // rows of an outer list are told apart by a screen reader.
        const listLabel = buildComparisonKey(path) || fieldKey;
        /**
         * Remove an item, then move focus to the remove button of the item that took its
         * place (or the one before, or Add item), so a keyboard user removing several
         * rows does not land back at the top of the page.
         */
        const removeAndRefocus = (index: number) => {
          if (!structure) return;
          structure.removeItem(path, index);
          window.setTimeout(() => {
            const box = Array.from(document.querySelectorAll(STRUCTURE_LIST_SELECTOR)).find(
              (el) => el.getAttribute('data-structure-list') === listKey,
            );
            if (!box) return;
            // This list's own controls, not those of a list nested in one of its items.
            const own = (selector: string) =>
              Array.from(box.querySelectorAll<HTMLElement>(selector)).filter((el) => el.closest(STRUCTURE_LIST_SELECTOR) === box);
            const removes = own(STRUCTURE_REMOVE_SELECTOR);
            const target = removes[index] ?? removes[index - 1] ?? own(STRUCTURE_ADD_SELECTOR)[0];
            target?.focus();
          }, 0);
        };
        // Look for array-level eval result (e.g., for checks array)
        let arrayEvalResult = null;
        if (showComparison && evaluationResults?.section_results) {
          let sectionResult = evaluationResults.section_results.find(
            (sr: Record<string, unknown>) => String(sr.section_id) === String(sectionId),
          );
          if (!sectionResult && evaluationResults.section_results.length === 1) {
            sectionResult = evaluationResults.section_results[0];
          }
          if (sectionResult?.attributes?.length > 0) {
            // Look for top-level attribute that matches our array name
            const attr = sectionResult.attributes.find(
              (a: Record<string, unknown>) =>
                a.name === fieldKey || (a.name as string)?.toLowerCase() === fieldKey?.toLowerCase(),
            );
            if (attr) {
              arrayEvalResult = {
                matched: attr.matched,
                score: attr.score,
                reason: attr.reason,
                evaluationMethod: attr.evaluation_method,
              };
            }
          }
        }

        return (
          <ExtBox
            padding="xs"
            style={{
              backgroundColor: arrayEvalResult && !arrayEvalResult.matched ? colorBackgroundStatusWarning : 'transparent',
              borderRadius: '4px',
            }}
          >
            <ExtBox fontSize="body-m" fontWeight="bold" padding="xxxs" onFocus={handleFocus}>
              <SpaceBetween direction="horizontal" size="xs">
                {onToggleCollapse && (
                  <span
                    onClick={() => onToggleCollapse(pathKey)}
                    onKeyDown={(e) => e.key === 'Enter' && onToggleCollapse(pathKey)}
                    role="button"
                    tabIndex={0}
                    style={{ cursor: 'pointer', userSelect: 'none' }}
                  >
                    {isCollapsed ? '▶' : '▼'}
                  </span>
                )}
                <span>
                  <FormattedMessage {...messages.itemCount} values={{ label, count: value.length }} />
                </span>
                {arrayEvalResult && !arrayEvalResult.matched && (
                  <ExtBox color="text-status-warning" fontSize="body-s">
                    ⚠
                  </ExtBox>
                )}
                {arrayEvalResult && arrayEvalResult.matched && showComparison && (
                  <ExtBox color="text-status-success" fontSize="body-s">
                    ✓
                  </ExtBox>
                )}
              </SpaceBetween>
              {showComparison && arrayEvalResult && (
                <ExtBox fontSize="body-s" color={arrayEvalResult.matched ? 'text-status-success' : 'text-status-warning'}>
                  {arrayEvalResult.reason ? (
                    <FormattedMessage
                      {...messages.listScoreWithReason}
                      values={{
                        score: formatPercent(arrayEvalResult.score, { fractionDigits: 1 }),
                        reason: String(arrayEvalResult.reason),
                      }}
                    />
                  ) : (
                    <FormattedMessage
                      {...messages.listScore}
                      values={{ score: formatPercent(arrayEvalResult.score, { fractionDigits: 1 }) }}
                    />
                  )}
                  {arrayEvalResult.evaluationMethod && (
                    <ExtBox fontSize="body-s" color="text-body-secondary">
                      <FormattedMessage {...messages.method} values={{ method: String(arrayEvalResult.evaluationMethod) }} />
                    </ExtBox>
                  )}
                </ExtBox>
              )}
            </ExtBox>
            {!isCollapsed && (
              <ExtBox padding={{ left: 'l' }}>
                <div data-structure-list={listKey}>
                  <SpaceBetween size="xs">
                    {value.map((item: unknown, index: number) => {
                      // Create a stable unique key for each array item
                      const itemKey = `arr-${fieldKey}-${path.join('.')}-${index}`;

                      // Extract confidence and geometry for array items
                      let itemConfidence;
                      let itemGeometry;

                      // Try to get from explainability_info if available
                      if (explainabilityInfo && Array.isArray(explainabilityInfo)) {
                        const [firstExplainabilityItem] = explainabilityInfo;

                        // Handle nested structure - navigate to the array field first
                        let arrayFieldInfo = firstExplainabilityItem;
                        path.forEach((pathPart: string | number) => {
                          if (arrayFieldInfo && typeof arrayFieldInfo === 'object' && (arrayFieldInfo as Record<string, unknown>)[pathPart as string]) {
                            // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
                            arrayFieldInfo = arrayFieldInfo[pathPart];
                          } else {
                            arrayFieldInfo = null;
                          }
                        });

                        // For arrays, the explainability info structure can be:
                        // 1. An array where each element has confidence/geometry (e.g., ENDORSEMENTS, RESTRICTIONS)
                        // 2. An object with nested structure
                        if (arrayFieldInfo && Array.isArray(arrayFieldInfo) && arrayFieldInfo[index]) {
                          const itemInfo = arrayFieldInfo[index];
                          if (itemInfo) {
                            itemConfidence = itemInfo.confidence;

                            // Extract geometry
                            if (itemInfo.geometry && Array.isArray(itemInfo.geometry) && itemInfo.geometry.length > 0) {
                              const geomData = itemInfo.geometry[0];
                              if (geomData.boundingBox && geomData.page !== undefined) {
                                itemGeometry = {
                                  boundingBox: geomData.boundingBox,
                                  page: geomData.page,
                                  vertices: geomData.vertices,
                                };
                              }
                            }
                          }
                        }
                      }

                      // Get baseline value for this array item
                      const arrayBaselineValue =
                        showComparison && baselineValue !== null && Array.isArray(baselineValue) ? baselineValue[index] : null;

                      const itemField = (
                        <FormFieldRenderer
                          key={itemKey}
                          fieldKey={`[${index}]`}
                          value={item}
                          onChange={(newVal: unknown) => {
                            if (!isReadOnly) {
                              const newArray = [...value];
                              newArray[index] = newVal;
                              onChange(newArray);
                            }
                          }}
                          onBaselineChange={
                            onBaselineChange
                              ? (newVal: unknown) => {
                                  if (!isReadOnly && baselineValue && Array.isArray(baselineValue)) {
                                    const newArray = [...baselineValue];
                                    newArray[index] = newVal;
                                    onBaselineChange(newArray);
                                  }
                                }
                              : undefined
                          }
                          isReadOnly={isReadOnly}
                          confidence={itemConfidence}
                          geometry={itemGeometry}
                          onFieldFocus={onFieldFocus}
                          onFieldPathSelect={onFieldPathSelect}
                          onFieldDoubleClick={onFieldDoubleClick}
                          path={[...path, index]}
                          explainabilityInfo={explainabilityInfo}
                          mergedConfig={mergedConfig}
                          baselineValue={arrayBaselineValue}
                          showComparison={showComparison}
                          evaluationResults={evaluationResults}
                          sectionId={sectionId}
                          collapsedPaths={collapsedPaths}
                          onToggleCollapse={onToggleCollapse}
                          filterMode={filterMode}
                          displayPath={[...displayPath, fieldKey]}
                          predictionChanges={predictionChanges}
                          editedFieldPaths={editedFieldPaths}
                          baselineChanges={baselineChanges}
                          valueLabel={valueLabel}
                          structureEditing={structureEditing}
                        />
                      );
                      if (!listEdit || !structure) return itemField;
                      // The item and its remove button side by side; the button removes this
                      // item and its confidence entry (the editor applies it).
                      return (
                        <div key={itemKey} style={{ display: 'flex', alignItems: 'flex-start', gap: '4px' }}>
                          <div style={{ flex: 1, minWidth: 0 }}>{itemField}</div>
                          <Button
                            data-structure-remove=""
                            variant="icon"
                            iconName="remove"
                            ariaLabel={intl.formatMessage(messages.removeItemAriaLabel, { index: index + 1, label: listLabel })}
                            disabled={!listEdit.canRemove}
                            disabledReason={
                              listEdit.canRemove ? undefined : intl.formatMessage(messages.removeItemAtMin, { min: listEdit.min })
                            }
                            onClick={() => removeAndRefocus(index)}
                          />
                        </div>
                      );
                    })}
                    {listEdit && structure && (
                      <Box>
                        <Button
                          data-structure-add=""
                          iconName="add-plus"
                          ariaLabel={intl.formatMessage(messages.addItemAriaLabel, { label: listLabel })}
                          disabled={!listEdit.canAdd}
                          disabledReason={listEdit.canAdd ? undefined : intl.formatMessage(messages.addItemAtMax, { max: listEdit.max })}
                          onClick={() => structure.addItem(path)}
                        >
                          <FormattedMessage {...messages.addItem} />
                        </Button>
                      </Box>
                    )}
                  </SpaceBetween>
                </div>
              </ExtBox>
            )}
          </ExtBox>
        );
      }

      default:
        return (
          <div
            /* Only a double-click, which is a mouse-only gesture by definition and
               duplicates nothing: every value row below carries its own click
               handler, and the locate control carries the keyboard path. */
            onDoubleClick={handleDoubleClick}
            /* See the note on the string case: not a button, because it contains one. */
            {...({ 'data-field-path': buildComparisonKey(path) || undefined } as Record<string, string | undefined>)}
            style={{ cursor: geometry ? 'pointer' : 'default' }}
          >
            <FormField
              label={
                <ExtBox>
                  {fieldKey}:
                  {/* Suppressed once a human has overwritten the value: the model
                      never produced this text, so its confidence says nothing about
                      it. Leaving it attached decorated hand-typed ground truth with
                      a score of, typically, 100%. */}
                  {confidenceInfo.hasConfidenceInfo && !hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color={confidenceColor} style={confidenceStyle}>
                      {confidenceInfo.displayMode === 'with-threshold' ? (
                        <FormattedMessage
                          {...messages.confidenceWithThreshold}
                          values={{
                            confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }),
                            threshold: formatPercent(confidenceInfo.confidenceThreshold ?? 0, { fractionDigits: 1 }),
                          }}
                        />
                      ) : (
                        <FormattedMessage
                          {...messages.confidence}
                          values={{ confidence: formatPercent(confidenceInfo.confidence ?? 0, { fractionDigits: 1 }) }}
                        />
                      )}
                    </ExtBox>
                  )}
                  {confidenceInfo.hasConfidenceInfo && hasLocalEdit && (
                    <ExtBox fontSize="body-s" padding={{ top: 'xxxs' }} color="text-body-secondary">
                      <FormattedMessage {...messages.editedNoConfidence} />
                    </ExtBox>
                  )}
                </ExtBox>
              }
              /* Not inside `label`: a label may not contain interactive content.
                 This is the fallback field shape, which has no value header row to
                 hang the locate control off. */
              secondaryControl={
                <FieldGeometryAffordance
                  fieldKey={fieldKey}
                  value={value}
                  geometry={geometry}
                  geometryAvailable={geometryAvailable}
                  hasFieldData={Boolean(confidenceInfo.hasEntry)}
                  onLocate={handleClick}
                />
              }
            >
              {isReadOnly ? (
                <div
                  style={{
                    backgroundColor: colorBackgroundCellShaded,
                    border: `1px solid ${colorBorderDividerDefault}`,
                    borderRadius: '4px',
                    minHeight: '32px',
                    display: 'flex',
                    alignItems: 'center',
                    color: colorTextBodyDefault,
                    padding: '4px 8px',
                    fontSize: '14px',
                  }}
                >
                  {String(value)}
                </div>
              ) : (
                <Input value={String(value)} onChange={({ detail }) => onChange(detail.value)} onFocus={handleFocus} />
              )}
            </FormField>
          </div>
        );
    }
  },
);

FormFieldRenderer.displayName = 'FormFieldRenderer';

export { buildComparisonKey, findNestedComparisonDetail };
export default FormFieldRenderer;
