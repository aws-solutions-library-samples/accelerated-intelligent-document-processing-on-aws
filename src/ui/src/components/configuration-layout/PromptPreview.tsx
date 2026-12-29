// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * PromptPreview component for the Configuration page.
 *
 * Renders a preview of the actual prompts sent to the LLM for each processing step
 * (Classification, Extraction, Confidence Assessment, Summarization) with config-derived
 * placeholders filled in and document-specific placeholders shown as highlighted markers.
 * The Extraction and Confidence previews COMPOSE the template that will actually run given
 * confidence.mode + geometry.mode (mirroring idp_common.extraction.prompt_assembly).
 *
 * This helps users understand what the LLM actually sees, enabling better optimization
 * of document class schemas and prompt templates.
 */

import React, { useState, useMemo, useCallback, useEffect } from 'react';
import {
  colorBackgroundCellShaded,
  colorBackgroundStatusSuccess,
  colorBackgroundStatusWarning,
  colorBorderDividerDefault,
  colorBorderStatusSuccess,
  colorBorderStatusWarning,
  colorTextBodyDefault,
  colorTextBodySecondary,
  colorTextStatusSuccess,
  colorTextStatusWarning,
} from '@cloudscape-design/design-tokens';
import { stripPromptCommentsInConfig } from './promptComments';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Box,
  SpaceBetween,
  FormField,
  Select,
  Container,
  Header,
  ColumnLayout,
  Badge,
  Tabs,
  CopyToClipboard,
  Alert,
} from '@cloudscape-design/components';
import {
  DEFS_FIELD,
  ID_FIELD,
  REF_FIELD,
  SCHEMA_FIELD,
  X_AWS_IDP_ALLOW_INTEGRATED_LISTS,
  X_AWS_IDP_EXTRACTION_MODEL,
  X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT,
  X_AWS_IDP_EXTRACTION_TASK_PROMPT,
  X_AWS_IDP_MULTI_INSTANCE,
} from '../../constants/schemaConstants';

// Line breaks and separators of the prompt text assembled below. They are what the model
// receives (and what the Python assembly writes), so they stay as the backend has them.
const NEWLINE = '\n';
const BLANK_LINE = '\n\n';
const CLASS_LIST_DESCRIPTION_OPEN = '  \t[ ';
const CLASS_LIST_DESCRIPTION_CLOSE = ' ]';
// The prompt text's own words and markup. The preview shows them and the model receives them as the
// backend writes them, so they stay English by design (docs/web-ui.md, "What stays English"). Their
// names are not ALL-CAPS, so the string-debt gate counts them.
const noSchemaAttributes = '(no schema)';
const attributesOverflowOpen = ', ...(+';
const attributesOverflowClose = ' more)';
const classBlockOpen = '<class name="';
const classBlockDescription = '">\n  <description>';
const classBlockAttributes = '</description>\n  <attributes>';
const classBlockClose = '</attributes>\n</class>';

// ─── Messages ────────────────────────────────────────────────────────────────

// Every user-facing string in the preview. `{key}`, `{setting}` and the like are
// configuration keys, setting names or code, passed as arguments so they are never
// translated. Text that is prompt CONTENT mirroring the backend (the class listings,
// the `Expected Schema:` label, the tool description) is not here: it is what the
// model receives, so it stays exactly as the backend writes it.
type Tokens = { readonly count: number };
type Coded = { readonly code: MessageTag };
const messages = defineMessages<{
  classTaskPrompt: { readonly key: string; readonly code: MessageTag };
  classTaskPromptIntegrated: NoMessageValues;
  classTaskPromptConfidenceFallback: { readonly block: string; readonly setting: string; readonly code: MessageTag };
  classTaskPromptConfidenceFallbackSimple: { readonly g1: string; readonly p1: string; readonly code: MessageTag };
  classTaskPromptNoBoxes: { readonly geometry: string; readonly setting: string; readonly code: MessageTag };
  confidenceStepClassFallback: NoMessageValues;
  classSystemPrompt: { readonly key: string; readonly setting: string; readonly code: MessageTag };
  classSystemPromptUnused: { readonly key: string; readonly setting: string; readonly code: MessageTag };
  stepClassification: NoMessageValues;
  stepClassificationSplitting: NoMessageValues;
  stepClassificationSection: NoMessageValues;
  stepExtraction: NoMessageValues;
  stepConfidence: NoMessageValues;
  stepSummarization: NoMessageValues;
  placeholderDocumentText: NoMessageValues;
  placeholderDocumentImage: NoMessageValues;
  placeholderExtractionResults: NoMessageValues;
  placeholderOcrTextConfidence: NoMessageValues;
  placeholderExpectedValue: NoMessageValues;
  placeholderActualValue: NoMessageValues;
  placeholderFewShotExamples: NoMessageValues;
  noClassSelected: NoMessageValues;
  noPromptTemplate: NoMessageValues;
  statModel: NoMessageValues;
  statModelNotConfigured: NoMessageValues;
  statModelFromClass: { readonly key: string; readonly code: MessageTag };
  statSystem: NoMessageValues;
  statRestatedSchema: NoMessageValues;
  statTask: NoMessageValues;
  statToolSchema: NoMessageValues;
  statTotal: NoMessageValues;
  statTokens: Tokens;
  statsCovers: NoMessageValues;
  statsCoversTool: NoMessageValues;
  statsCoversStructuredOutput: NoMessageValues;
  statsCoversAdvanced: NoMessageValues;
  statsCoversAdvancedRestated: NoMessageValues;
  stepLabel: NoMessageValues;
  stepDescription: NoMessageValues;
  classLabel: NoMessageValues;
  classDescription: NoMessageValues;
  classPlaceholder: NoMessageValues;
  classEmpty: NoMessageValues;
  bboxAppended: { readonly geometry: string };
  bboxNone: { readonly geometry: string };
  extractionDowngraded: { readonly setting: string; readonly snippet: string };
  extractionIntegrated: NoMessageValues;
  extractionOnly: NoMessageValues;
  confidenceOff: NoMessageValues;
  confidenceIntegrated: NoMessageValues;
  confidenceSeparate: NoMessageValues;
  divergenceHeader: NoMessageValues;
  divergenceForcedTool: {
    readonly setting: string;
    readonly pattern: string;
    readonly count: number;
    readonly strong: MessageTag;
    readonly code: MessageTag;
  };
  divergenceRestatesSchema: {
    readonly setting: string;
    readonly label: string;
    readonly nullType: string;
    readonly strong: MessageTag;
    readonly code: MessageTag;
  };
  divergenceWrapped: { readonly setting: string; readonly strong: MessageTag; readonly code: MessageTag };
  divergenceProbe: { readonly setting: string; readonly property: string; readonly strong: MessageTag; readonly code: MessageTag };
  divergenceAuthoritative: NoMessageValues;
  aboutHeader: NoMessageValues;
  aboutBody: { readonly green: MessageTag; readonly yellow: MessageTag };
  tabTask: Tokens;
  tabSystem: Tokens;
  tabSystemBuiltIn: NoMessageValues;
  tabToolSchema: Tokens;
  tabRawTask: NoMessageValues;
  tabRawSystem: NoMessageValues;
  copyTaskAria: NoMessageValues;
  copyTaskSuccess: NoMessageValues;
  copySystemAria: NoMessageValues;
  copySystemSuccess: NoMessageValues;
  copyToolAria: NoMessageValues;
  copyToolSuccess: NoMessageValues;
  copyRawTaskAria: NoMessageValues;
  copyRawSystemAria: NoMessageValues;
  copyRawSuccess: NoMessageValues;
  copyFailed: NoMessageValues;
  systemBuiltIn: { readonly setting: string; readonly code: MessageTag };
  systemRestated: { readonly label: string; readonly strong: MessageTag; readonly code: MessageTag };
  rawSystemNotSent: NoMessageValues;
  toolSchemaNote: {
    readonly toolChoice: string;
    readonly pattern: string;
    readonly count: number;
    readonly names: string;
    readonly strong: MessageTag;
    readonly code: MessageTag;
  };
  settingForcedTool: NoMessageValues;
  settingRestateSchema: NoMessageValues;
  settingMultiInstance: NoMessageValues;
  settingMultiInstanceDetection: NoMessageValues;
  noTaskTemplate: NoMessageValues;
  noSystemTemplate: NoMessageValues;
  substitutionHeader: NoMessageValues;
  substitutionSchemaHeading: { readonly placeholder: string; readonly className: string };
  substitutionSchemaBody: NoMessageValues;
  substitutionClassListHeading: { readonly placeholder: string };
  substitutionClassListBody: NoMessageValues;
  substitutionAttributesHeading: { readonly placeholder: string };
  substitutionAttributesBody: {
    readonly cap: number;
    readonly marker: string;
    readonly strong: MessageTag;
    readonly em: MessageTag;
    readonly link: MessageTag;
  } & Coded;
}>({
  classTaskPrompt: {
    id: 'configuration.promptPreview.classTaskPrompt',
    defaultMessage:
      'This class sets its own extraction task prompt (<code>{key}</code>), so the Task Prompt tab shows it. The backend sends it in place of the configured extraction prompt.',
    description:
      "Note above the Extraction step of the Preview prompts dialog when the selected document class has its own task prompt. {key} is the class's configuration key for that prompt. 'Task Prompt' names a tab below.",
  },
  classTaskPromptIntegrated: {
    id: 'configuration.promptPreview.classTaskPromptIntegrated',
    defaultMessage:
      'Integrated confidence is configured, and the class prompt replaces the extraction + confidence template as well, so the confidence instruction in that template is not sent for this class.',
    description:
      'Second line of the class-task-prompt note above the Extraction step of the Preview prompts dialog, shown when confidence scoring is set to integrated (one inference returns each value with its confidence).',
  },
  classTaskPromptConfidenceFallback: {
    id: 'configuration.promptPreview.classTaskPromptConfidenceFallback',
    defaultMessage:
      'This class prompt does not ask for confidence, so unless the agent reports it on its own, the standalone Assessment step scores this class instead, at the cost of a second inference. To keep the single inference, add the <code>{block}</code> block from <code>{setting}</code> to the class prompt.',
    description:
      'Line of the class-task-prompt note above the Extraction step of the Preview prompts dialog, in Advanced extraction mode with integrated confidence, when the class prompt has no confidence instruction. {block} is the name of a prompt section and {setting} a configuration key; neither is translated. Assessment is the name of a processing step.',
  },
  classTaskPromptConfidenceFallbackSimple: {
    id: 'configuration.promptPreview.classTaskPromptConfidenceFallbackSimple',
    defaultMessage:
      'Simple mode reads inline confidence only from a response in the 1S-TopK candidate format (<code>{g1}</code>/<code>{p1}</code>). Unless this class prompt asks for that format, the response carries no inline confidence, and the standalone Assessment step scores this class instead, at the cost of a second inference.',
    description:
      'Line of the class-task-prompt note above the Extraction step of the Preview prompts dialog, in Simple extraction mode with integrated confidence. 1S-TopK is the name of a prompt technique; {g1} and {p1} are field names in its response format. None of them is translated. Assessment is the name of a processing step.',
  },
  classTaskPromptNoBoxes: {
    id: 'configuration.promptPreview.classTaskPromptNoBoxes',
    defaultMessage:
      'Geometry mode <code>{geometry}</code> asks the model for bounding boxes through <code>{setting}</code>, which is not appended to this class prompt. When confidence for this class is reported inline, the Assessment step that would otherwise carry that instruction does not run, so the class gets no model bounding boxes unless its own prompt asks for them.',
    description:
      'Line of the class-task-prompt note above the Extraction step of the Preview prompts dialog, with integrated confidence and a geometry mode in which the model draws bounding boxes. {geometry} is that mode and {setting} a configuration key; neither is translated. Assessment is the name of a processing step.',
  },
  confidenceStepClassFallback: {
    id: 'configuration.promptPreview.confidenceStepClassFallback',
    defaultMessage:
      'Integrated confidence is configured, but the selected class sets its own extraction task prompt, which replaces the integrated template. Unless confidence for this class comes back inline, the standalone Assessment step scores it with this prompt. See the Extraction step.',
    description:
      'Note above the Confidence Assessment step of the Preview prompts dialog, with integrated confidence, when the selected class has its own extraction task prompt. Assessment and Extraction are names of processing steps.',
  },
  classSystemPrompt: {
    id: 'configuration.promptPreview.classSystemPrompt',
    defaultMessage:
      'This class sets its own extraction system prompt (<code>{key}</code>), so the System Prompt tab shows it in place of <code>{setting}</code>.',
    description:
      "Note above the Extraction step of the Preview prompts dialog in Simple extraction mode when the selected class has its own system prompt. {key} is the class's configuration key, {setting} the configured system prompt's key. 'System Prompt' names a tab below.",
  },
  classSystemPromptUnused: {
    id: 'configuration.promptPreview.classSystemPromptUnused',
    defaultMessage:
      'This class sets its own extraction system prompt (<code>{key}</code>), which only Simple extraction mode sends. In Advanced mode the agent uses its own built-in system prompt, which this preview does not display, so neither this class key nor <code>{setting}</code> is sent.',
    description:
      "Note above the Extraction step of the Preview prompts dialog in Advanced extraction mode when the selected class has its own system prompt. {key} is the class's configuration key and {setting} the configured system prompt's key; neither is translated. Simple and Advanced are the two extraction modes.",
  },
  stepClassification: {
    id: 'configuration.promptPreview.step.classification',
    defaultMessage: 'Classification: split and classify together',
    description:
      'Option of the Processing Step list in the Preview prompts dialog: the single classification call that both splits a document into sections and classifies them.',
  },
  stepClassificationSplitting: {
    id: 'configuration.promptPreview.step.classificationSplitting',
    defaultMessage: 'Classification: splitting (split then classify)',
    description:
      'Option of the Processing Step list in the Preview prompts dialog: the first of the two classification calls of the split-then-classify strategy, which only finds the section boundaries.',
  },
  stepClassificationSection: {
    id: 'configuration.promptPreview.step.classificationSection',
    defaultMessage: 'Classification: section classification (split then classify)',
    description:
      'Option of the Processing Step list in the Preview prompts dialog: the second of the two classification calls of the split-then-classify strategy, which classifies each section found.',
  },
  stepExtraction: {
    id: 'configuration.promptPreview.step.extraction',
    defaultMessage: 'Extraction',
    description: 'Option of the Processing Step list in the Preview prompts dialog: the extraction processing step.',
  },
  stepConfidence: {
    id: 'configuration.promptPreview.step.confidence',
    defaultMessage: 'Confidence Assessment',
    description: 'Option of the Processing Step list in the Preview prompts dialog: the confidence assessment processing step.',
  },
  stepSummarization: {
    id: 'configuration.promptPreview.step.summarization',
    defaultMessage: 'Summarization',
    description: 'Option of the Processing Step list in the Preview prompts dialog: the summarization processing step.',
  },
  placeholderDocumentText: {
    id: 'configuration.promptPreview.placeholder.documentText',
    defaultMessage: 'Document OCR text will be inserted here at runtime',
    description:
      'Marker shown inside a previewed prompt, in square brackets after an icon, where the document text is inserted when a document is processed.',
  },
  placeholderDocumentImage: {
    id: 'configuration.promptPreview.placeholder.documentImage',
    defaultMessage: 'Document page image(s) will be inserted here at runtime',
    description:
      'Marker shown inside a previewed prompt, in square brackets after an icon, where the page images are inserted when a document is processed.',
  },
  placeholderExtractionResults: {
    id: 'configuration.promptPreview.placeholder.extractionResults',
    defaultMessage: 'Extraction results JSON will be inserted here at runtime',
    description:
      'Marker shown inside a previewed prompt, in square brackets after an icon, where the extraction results (as JSON) are inserted when a document is processed.',
  },
  placeholderOcrTextConfidence: {
    id: 'configuration.promptPreview.placeholder.ocrTextConfidence',
    defaultMessage: 'OCR text with confidence scores will be inserted here at runtime',
    description:
      'Marker shown inside a previewed prompt, in square brackets after an icon, where the OCR text with its confidence scores is inserted when a document is processed.',
  },
  placeholderExpectedValue: {
    id: 'configuration.promptPreview.placeholder.expectedValue',
    defaultMessage: 'Expected value will be inserted here at runtime',
    description:
      'Marker shown inside a previewed prompt, in square brackets after an icon, where the expected value of a field is inserted at run time.',
  },
  placeholderActualValue: {
    id: 'configuration.promptPreview.placeholder.actualValue',
    defaultMessage: 'Actual extracted value will be inserted here at runtime',
    description:
      'Marker shown inside a previewed prompt, in square brackets after an icon, where the value actually extracted for a field is inserted at run time.',
  },
  placeholderFewShotExamples: {
    id: 'configuration.promptPreview.placeholder.fewShotExamples',
    defaultMessage: 'Few-shot examples from class configuration will be inserted here at runtime',
    description:
      "Marker shown inside a previewed prompt, in square brackets after an icon, where the class's few-shot examples are inserted at run time.",
  },
  noClassSelected: {
    id: 'configuration.promptPreview.noClassSelected',
    defaultMessage: 'No class selected',
    description:
      'Shown in square brackets inside a previewed extraction or confidence prompt in place of the class name and schema, when no document class is selected.',
  },
  noPromptTemplate: {
    id: 'configuration.promptPreview.noPromptTemplate',
    defaultMessage: 'No prompt template configured for this step.',
    description: 'Empty state of a prompt tab in the Preview prompts dialog when the selected step has no prompt.',
  },
  statModel: {
    id: 'configuration.promptPreview.stat.model',
    defaultMessage: 'Model',
    description: 'Badge in the statistics row of the Preview prompts dialog, before the ID of the model the step calls.',
  },
  statModelNotConfigured: {
    id: 'configuration.promptPreview.stat.modelNotConfigured',
    defaultMessage: 'Not configured',
    description: 'Shown after the Model badge in the Preview prompts dialog when the step has no model set.',
  },
  statModelFromClass: {
    id: 'configuration.promptPreview.stat.modelFromClass',
    defaultMessage: "(this class's <code>{key}</code>)",
    description:
      "Shown after the model ID in the statistics row of the Preview prompts dialog when the selected document class sets its own extraction model, which the backend uses instead of the configured one. {key} is the class's configuration key; it is not translated.",
  },
  statSystem: {
    id: 'configuration.promptPreview.stat.system',
    defaultMessage: 'System',
    description: 'Badge in the statistics row of the Preview prompts dialog, before the estimated token count of the system prompt.',
  },
  statRestatedSchema: {
    id: 'configuration.promptPreview.stat.restatedSchema',
    defaultMessage: 'Restated schema',
    description:
      "Badge in the statistics row of the Preview prompts dialog, in Advanced extraction mode, before the estimated token count of the class schema the backend appends to the agent's system prompt.",
  },
  statTask: {
    id: 'configuration.promptPreview.stat.task',
    defaultMessage: 'Task',
    description: 'Badge in the statistics row of the Preview prompts dialog, before the estimated token count of the task prompt.',
  },
  statToolSchema: {
    id: 'configuration.promptPreview.stat.toolSchema',
    defaultMessage: 'Tool schema',
    description:
      'Badge in the statistics row of the Preview prompts dialog, before the estimated token count of the tool definition sent with the request when Schema Enforcement: Forced Tool is on.',
  },
  statTotal: {
    id: 'configuration.promptPreview.stat.total',
    defaultMessage: 'Total (est.)',
    description:
      'Badge in the statistics row of the Preview prompts dialog, before the estimated total token count. "est." abbreviates estimated.',
  },
  statTokens: {
    id: 'configuration.promptPreview.stat.tokens',
    defaultMessage: '{count, plural, one {~# token} other {~# tokens}}',
    description: 'Estimated token count after a badge in the statistics row of the Preview prompts dialog. ~ means approximately.',
  },
  statsCovers: {
    id: 'configuration.promptPreview.stat.covers',
    defaultMessage:
      "Covers the system prompt and task prompt. Excludes document text and page images, few-shot examples, and the model's reply.",
    description: 'Small print at the end of the statistics row of the Preview prompts dialog, saying what the token total counts.',
  },
  statsCoversTool: {
    id: 'configuration.promptPreview.stat.coversTool',
    defaultMessage:
      "Covers the system prompt, task prompt and tool schema. Excludes document text and page images, few-shot examples, and the model's reply.",
    description:
      'Small print at the end of the statistics row of the Preview prompts dialog, saying what the token total counts, when a tool definition is sent with the request.',
  },
  statsCoversStructuredOutput: {
    id: 'configuration.promptPreview.stat.coversStructuredOutput',
    defaultMessage:
      "Covers the system prompt and task prompt. Excludes the class schema, which structured outputs sends with the request as the reply's format, document text and page images, few-shot examples, and the model's reply.",
    description:
      "Small print at the end of the statistics row of the Preview prompts dialog, saying what the token total counts, when Schema Enforcement: Structured Outputs applies: the request then carries the class schema as the format the reply must follow, and the preview does not count it. 'structured outputs' is the Amazon Bedrock feature of that name.",
  },
  statsCoversAdvanced: {
    id: 'configuration.promptPreview.stat.coversAdvanced',
    defaultMessage:
      "Covers the task prompt. Excludes the agent's built-in system prompt and the schema of its extraction tool, document text and page images, few-shot examples, and the model's reply.",
    description:
      "Small print at the end of the statistics row of the Preview prompts dialog, saying what the token total counts, in Advanced extraction mode, where the agent's own system prompt and the schema of the tool it fills in are not shown or counted.",
  },
  statsCoversAdvancedRestated: {
    id: 'configuration.promptPreview.stat.coversAdvancedRestated',
    defaultMessage:
      "Covers the task prompt and the schema restated in the system prompt. Excludes the agent's built-in system prompt and the schema of its extraction tool, which the request carries as well, document text and page images, few-shot examples, and the model's reply.",
    description:
      "Small print at the end of the statistics row of the Preview prompts dialog, saying what the token total counts, in Advanced extraction mode when the class schema is appended to the agent's system prompt. The tool schema is sent in addition to that restated copy.",
  },
  stepLabel: {
    id: 'configuration.promptPreview.stepLabel',
    defaultMessage: 'Processing Step',
    description: 'Label of the list in the Preview prompts dialog that selects which processing step to preview.',
  },
  stepDescription: {
    id: 'configuration.promptPreview.stepDescription',
    defaultMessage: 'Select a pipeline step to preview its prompts',
    description: 'Description under the Processing Step label in the Preview prompts dialog.',
  },
  classLabel: {
    id: 'configuration.promptPreview.classLabel',
    defaultMessage: 'Document Class',
    description: 'Label of the list in the Preview prompts dialog that selects the document class whose prompt is previewed.',
  },
  classDescription: {
    id: 'configuration.promptPreview.classDescription',
    defaultMessage: 'Select a class to see how its schema appears in the prompt',
    description: 'Description under the Document Class label in the Preview prompts dialog.',
  },
  classPlaceholder: {
    id: 'configuration.promptPreview.classPlaceholder',
    defaultMessage: 'Select a document class...',
    description: 'Placeholder of the Document Class list in the Preview prompts dialog before a class is chosen.',
  },
  classEmpty: {
    id: 'configuration.promptPreview.classEmpty',
    defaultMessage: 'No document classes configured',
    description: 'Shown in the open Document Class list of the Preview prompts dialog when the configuration has no classes.',
  },
  bboxAppended: {
    id: 'configuration.promptPreview.bboxAppended',
    defaultMessage: 'The bounding-box instruction block is appended (Geometry mode: {geometry}).',
    description:
      'Second sentence of the note above the Extraction or Confidence Assessment step of the Preview prompts dialog. {geometry} is the configured geometry mode, a configuration value that is not translated.',
  },
  bboxNone: {
    id: 'configuration.promptPreview.bboxNone',
    defaultMessage: 'No bounding-box block (Geometry mode: {geometry}).',
    description:
      'Second sentence of the note above the Extraction or Confidence Assessment step of the Preview prompts dialog. {geometry} is the configured geometry mode, a configuration value that is not translated.',
  },
  extractionDowngraded: {
    id: 'configuration.promptPreview.extractionDowngraded',
    defaultMessage:
      "Integrated confidence is configured, but this class declares list fields (a multi-instance class's instances array counts), so for its sections the backend sends the PLAIN extraction prompt shown here ({setting}) and scores confidence in a separate pass — Simple + integrated loses list rows silently. To keep 1S-TopK on this class, set {snippet} on it once you have verified its lists come back complete.",
    description:
      'Note above the Extraction step of the Preview prompts dialog in Simple mode with integrated confidence, when the class has list fields. {setting} is a configuration key and {snippet} a configuration line; neither is translated. 1S-TopK is the name of a prompt technique, not translated.',
  },
  extractionIntegrated: {
    id: 'configuration.promptPreview.extractionIntegrated',
    defaultMessage: 'Integrated confidence mode: showing the extraction + confidence template (one inference emits value and confidence).',
    description: 'Note above the Extraction step of the Preview prompts dialog when confidence scoring is integrated into extraction.',
  },
  extractionOnly: {
    id: 'configuration.promptPreview.extractionOnly',
    defaultMessage: 'Showing the extraction-only template (confidence scoring is off or runs separately).',
    description: 'Note above the Extraction step of the Preview prompts dialog when confidence scoring is off or separate.',
  },
  confidenceOff: {
    id: 'configuration.promptPreview.confidenceOff',
    defaultMessage: 'Confidence scoring mode is Off — this prompt is not used.',
    description: 'Warning above the Confidence Assessment step of the Preview prompts dialog when confidence scoring is off.',
  },
  confidenceIntegrated: {
    id: 'configuration.promptPreview.confidenceIntegrated',
    defaultMessage:
      'Integrated confidence mode: confidence is produced inside the Extraction inference — this confidence-only prompt is NOT used. See the Extraction step.',
    description:
      'Note above the Confidence Assessment step of the Preview prompts dialog when confidence is integrated into extraction. Extraction is the name of a processing step.',
  },
  confidenceSeparate: {
    id: 'configuration.promptPreview.confidenceSeparate',
    defaultMessage:
      'Separate confidence mode: this prompt runs as a second inference (Advanced in-shard) or the standalone Assessment step.',
    description:
      'Note above the Confidence Assessment step of the Preview prompts dialog when confidence is scored separately. Advanced is an extraction mode and Assessment the name of a processing step.',
  },
  divergenceHeader: {
    id: 'configuration.promptPreview.divergence.header',
    defaultMessage: 'The real prompt differs from this preview',
    description: 'Header of the warning in the Preview prompts dialog listing the server-side changes the preview cannot show exactly.',
  },
  settingForcedTool: {
    id: 'configuration.promptPreview.setting.forcedTool',
    defaultMessage: 'Schema Enforcement: Forced Tool',
    description:
      'The name of a setting, shown in bold in the warnings of the Preview prompts dialog: the Forced Tool section of the configuration editor (Schema Enforcement), without its "(experimental)" suffix. Use the same wording as that section heading.',
  },
  settingRestateSchema: {
    id: 'configuration.promptPreview.setting.restateSchema',
    defaultMessage: "Repeat the document schema in the agent's system prompt",
    description:
      "The name of a setting, shown in bold in a warning of the Preview prompts dialog: the Advanced extraction option that repeats the document schema in the agent's system prompt.",
  },
  settingMultiInstance: {
    id: 'configuration.promptPreview.setting.multiInstance',
    defaultMessage: 'Multi-instance Sections',
    description:
      "The name of a setting, shown in bold in a warning of the Preview prompts dialog: the document class option (in the Document Schema editor) that wraps a class in a list of instances. Use the same wording as that option's label.",
  },
  settingMultiInstanceDetection: {
    id: 'configuration.promptPreview.setting.multiInstanceDetection',
    defaultMessage: 'Multi-instance Section Detection',
    description:
      'The name of a setting, shown in bold in a warning of the Preview prompts dialog: the extraction option that asks the model how many instances a section holds. Use the same wording as that section heading in the configuration editor.',
  },
  divergenceForcedTool: {
    id: 'configuration.promptPreview.divergence.forcedTool',
    defaultMessage:
      '<strong>{setting}</strong> is on, so the schema also travels as a required tool — see the <strong>Tool Schema</strong> tab, which is counted in the token total. Property names outside <code>{pattern}</code> are rewritten to a wire-safe spelling for the request and restored to exactly what you authored in the stored result, so the tab shows your names, not the sanitized ones{count, plural, =0 {} one { (# on this class)} other { (# on this class)}}.',
    description:
      "Line of the warning in the Preview prompts dialog when Schema Enforcement: Forced Tool is on. {setting} is that setting's name as the settings form shows it, worded by its own message in the UI language: a noun phrase of any gender or number, or an infinitive phrase, so the sentence must not agree with it (in French, introduce it as « Le paramètre <strong>{setting}</strong> est activé »). {pattern} is a regular expression and is not translated. 'Tool Schema' names a tab below. {count} is how many property names of the selected class are rewritten.",
  },
  divergenceRestatesSchema: {
    id: 'configuration.promptPreview.divergence.restatesSchema',
    defaultMessage:
      "<strong>{setting}</strong> is on, so the agent's built-in system prompt ends with the <code>{label}</code> block, which the <strong>System Prompt</strong> tab below shows — as an <strong>approximation</strong>. The backend restates a JSON Schema generated from a Pydantic model built from this class, not the class schema itself: every field there gains a <code>title</code>, every optional field becomes an <code>anyOf</code> with <code>{nullType}</code>, and object-level descriptions are dropped. The real block is therefore substantially LARGER than the one shown (on the shipped lending presets, roughly 1.7–2.9x), so treat this as a floor on the cost of leaving the restatement on.",
    description:
      "Line of the warning in the Preview prompts dialog in Advanced extraction mode when the class schema is repeated in the agent's system prompt. {setting} is that setting's name as the settings form shows it, worded by its own message in the UI language: a noun phrase of any gender or number, or an infinitive phrase, so the sentence must not agree with it (in French, introduce it as « Le paramètre <strong>{setting}</strong> est activé »). {label} is the block's label in the prompt and is not translated, nor are the code terms title and anyOf or {nullType}, a JSON fragment. 'System Prompt' names a tab below. Pydantic is a product name.",
  },
  divergenceWrapped: {
    id: 'configuration.promptPreview.divergence.wrapped',
    defaultMessage:
      '<strong>{setting}</strong> is on for this class, so the schema actually sent wraps the fields below in an <code>instances[]</code> array — one entry per instance found in the section.',
    description:
      "Line of the warning in the Preview prompts dialog when the selected class is multi-instance. {setting} is that setting's name as the schema editor shows it, worded by its own message in the UI language: a noun phrase of any gender or number, so the sentence must not agree with it (in French, introduce it as « Le paramètre <strong>{setting}</strong> est activé »). instances[] is not translated.",
  },
  divergenceProbe: {
    id: 'configuration.promptPreview.divergence.probe',
    defaultMessage:
      '<strong>{setting}</strong> is on, so one extra property (<code>{property}</code>) is added to the schema sent for every class, asking the model how many instances the pages contain. When Advanced mode splits a section into page-range shards, each shard is asked about its own pages and the section reports the largest answer as a minimum. It is stripped from the result and never appears in your extracted data.',
    description:
      "Line of the warning in the Preview prompts dialog when multi-instance section detection is on. {setting} is that setting's name as the settings form shows it, worded by its own message in the UI language: a noun phrase of any gender or number, so the sentence must not agree with it (in French, introduce it as « Le paramètre <strong>{setting}</strong> est activé »). {property} is a property name and is not translated. Advanced is an extraction mode.",
  },
  divergenceAuthoritative: {
    id: 'configuration.promptPreview.divergence.authoritative',
    defaultMessage: "The section's stored metadata is the authoritative record of what was sent.",
    description: 'Last line of the warning in the Preview prompts dialog listing what the preview cannot show exactly.',
  },
  aboutHeader: {
    id: 'configuration.promptPreview.about.header',
    defaultMessage: 'About Prompt Preview',
    description: 'Header of the information box in the Preview prompts dialog that explains the highlighting.',
  },
  aboutBody: {
    id: 'configuration.promptPreview.about.body',
    defaultMessage:
      'This preview shows the actual prompts sent to the LLM. <green>Green highlighted text</green> shows configuration-derived values (class names, attribute schemas) substituted from your config. <yellow>Yellow highlighted text</yellow> indicates runtime placeholders filled with actual document content during processing.',
    description:
      'Body of the information box in the Preview prompts dialog. The <green> and <yellow> tags render their text on a green and on a yellow background, matching the highlighting in the prompts.',
  },
  tabTask: {
    id: 'configuration.promptPreview.tab.task',
    defaultMessage: '{count, plural, one {Task Prompt (~# token)} other {Task Prompt (~# tokens)}}',
    description:
      'Tab of the Preview prompts dialog showing the rendered task prompt, with its estimated token count. ~ means approximately.',
  },
  tabSystem: {
    id: 'configuration.promptPreview.tab.system',
    defaultMessage: '{count, plural, one {System Prompt (~# token)} other {System Prompt (~# tokens)}}',
    description:
      'Tab of the Preview prompts dialog showing the rendered system prompt, with its estimated token count. ~ means approximately.',
  },
  tabSystemBuiltIn: {
    id: 'configuration.promptPreview.tab.systemBuiltIn',
    defaultMessage: 'System Prompt (built-in)',
    description:
      'Tab of the Preview prompts dialog in Advanced extraction mode, where the agent uses its own built-in system prompt, which the tab does not display.',
  },
  tabToolSchema: {
    id: 'configuration.promptPreview.tab.toolSchema',
    defaultMessage: '{count, plural, one {Tool Schema (~# token)} other {Tool Schema (~# tokens)}}',
    description:
      'Tab of the Preview prompts dialog showing the tool definition sent with the request when Schema Enforcement: Forced Tool is on, with its estimated token count.',
  },
  tabRawTask: {
    id: 'configuration.promptPreview.tab.rawTask',
    defaultMessage: 'Raw Task Template',
    description: 'Tab of the Preview prompts dialog showing the task prompt template as typed, before placeholders are filled.',
  },
  tabRawSystem: {
    id: 'configuration.promptPreview.tab.rawSystem',
    defaultMessage: 'Raw System Template',
    description: 'Tab of the Preview prompts dialog showing the system prompt template as typed, before placeholders are filled.',
  },
  copyTaskAria: {
    id: 'configuration.promptPreview.copy.taskAria',
    defaultMessage: 'Copy task prompt',
    description: 'Accessible name of the copy button on the Task Prompt tab of the Preview prompts dialog.',
  },
  copyTaskSuccess: {
    id: 'configuration.promptPreview.copy.taskSuccess',
    defaultMessage: 'Task prompt copied',
    description: 'Shown after the task prompt is copied to the clipboard in the Preview prompts dialog.',
  },
  copySystemAria: {
    id: 'configuration.promptPreview.copy.systemAria',
    defaultMessage: 'Copy system prompt',
    description: 'Accessible name of the copy button on the System Prompt tab of the Preview prompts dialog.',
  },
  copySystemSuccess: {
    id: 'configuration.promptPreview.copy.systemSuccess',
    defaultMessage: 'System prompt copied',
    description: 'Shown after the system prompt is copied to the clipboard in the Preview prompts dialog.',
  },
  copyToolAria: {
    id: 'configuration.promptPreview.copy.toolAria',
    defaultMessage: 'Copy tool schema',
    description: 'Accessible name of the copy button on the Tool Schema tab of the Preview prompts dialog.',
  },
  copyToolSuccess: {
    id: 'configuration.promptPreview.copy.toolSuccess',
    defaultMessage: 'Tool schema copied',
    description: 'Shown after the tool schema is copied to the clipboard in the Preview prompts dialog.',
  },
  copyRawTaskAria: {
    id: 'configuration.promptPreview.copy.rawTaskAria',
    defaultMessage: 'Copy raw task template',
    description: 'Accessible name of the copy button on the Raw Task Template tab of the Preview prompts dialog.',
  },
  copyRawSystemAria: {
    id: 'configuration.promptPreview.copy.rawSystemAria',
    defaultMessage: 'Copy raw system template',
    description: 'Accessible name of the copy button on the Raw System Template tab of the Preview prompts dialog.',
  },
  copyRawSuccess: {
    id: 'configuration.promptPreview.copy.rawSuccess',
    defaultMessage: 'Raw template copied',
    description: 'Shown after a raw prompt template is copied to the clipboard in the Preview prompts dialog.',
  },
  copyFailed: {
    id: 'configuration.promptPreview.copy.failed',
    defaultMessage: 'Failed to copy',
    description: 'Shown when copying a prompt to the clipboard fails in the Preview prompts dialog.',
  },
  systemBuiltIn: {
    id: 'configuration.promptPreview.systemBuiltIn',
    defaultMessage:
      'In Advanced extraction mode the agent receives its own built-in system prompt, which this preview does not display, and <code>{setting}</code> is not sent. The built-in prompt is not counted in the token total.',
    description:
      "Note on the System Prompt tab of the Preview prompts dialog in Advanced extraction mode. {setting} is the configured system prompt's configuration key; it is not translated.",
  },
  systemRestated: {
    id: 'configuration.promptPreview.systemRestated',
    defaultMessage:
      'Below is the config-derived <code>{label}</code> block that Advanced (agentic) extraction appends to that built-in prompt, shown as an <strong>approximation</strong>: the real one is generated from a Pydantic model built from this class and runs roughly 1.7–2.9x larger. See the warning above.',
    description:
      "Second note on the System Prompt tab of the Preview prompts dialog in Advanced extraction mode, when the class schema is appended to the agent's system prompt. {label} is the block's label in the prompt; it is not translated. Pydantic is a product name.",
  },
  rawSystemNotSent: {
    id: 'configuration.promptPreview.rawSystemNotSent',
    defaultMessage: 'Not sent in Advanced extraction mode: the agent uses its own built-in system prompt.',
    description:
      'Note on the Raw System Template tab of the Preview prompts dialog in Advanced extraction mode, above the configured system prompt.',
  },
  toolSchemaNote: {
    id: 'configuration.promptPreview.toolSchemaNote',
    defaultMessage:
      'Sent as a Converse <code>toolConfig</code> alongside the prompts above, with <code>{toolChoice}</code> so the model must call it. Its tokens are billed as input like any other part of the request, which is why they are in the total above — counted from the compact form actually serialized onto the request, not from the indentation added here for readability. Property names are shown <strong>as you authored them</strong>: names outside <code>{pattern}</code> are rewritten to a wire-safe spelling for the request and restored in the stored result{count, plural, =0 { — none on this class} one { — # name on this class ({names})} other { — # names on this class ({names})}}. The <code>x-aws-idp-*</code> extensions and the schema-document keywords (<code>$id</code>, <code>$schema</code>) are stripped, as they are on the wire.',
    description:
      'Note on the Tool Schema tab of the Preview prompts dialog. Converse is an Amazon Bedrock API name. {toolChoice} and the other code terms are request fields and {pattern} a regular expression; none is translated. {count} is how many property names of the class are rewritten and {names} lists the first of them.',
  },
  noTaskTemplate: {
    id: 'configuration.promptPreview.noTaskTemplate',
    defaultMessage: 'No task prompt template configured.',
    description: 'Empty state of the Raw Task Template tab of the Preview prompts dialog.',
  },
  noSystemTemplate: {
    id: 'configuration.promptPreview.noSystemTemplate',
    defaultMessage: 'No system prompt template configured.',
    description: 'Empty state of the Raw System Template tab of the Preview prompts dialog.',
  },
  substitutionHeader: {
    id: 'configuration.promptPreview.substitution.header',
    defaultMessage: 'Substitution Details',
    description: 'Header of the panel at the bottom of the Preview prompts dialog showing the values filled into the prompt placeholders.',
  },
  substitutionSchemaHeading: {
    id: 'configuration.promptPreview.substitution.schemaHeading',
    defaultMessage: '{placeholder} → Cleaned JSON Schema for "{className}"',
    description:
      'Heading in the Substitution Details panel of the Preview prompts dialog. {placeholder} is a prompt placeholder and {className} a document class name; neither is translated.',
  },
  substitutionSchemaBody: {
    id: 'configuration.promptPreview.substitution.schemaBody',
    defaultMessage:
      'This is the cleaned version of the class JSON Schema (with x-aws-idp-* custom fields removed) that gets inserted into the prompt. This is what the LLM sees when extracting/assessing attributes.',
    description:
      'Explanation under the cleaned-schema heading of the Substitution Details panel of the Preview prompts dialog. x-aws-idp-* is a code term.',
  },
  substitutionClassListHeading: {
    id: 'configuration.promptPreview.substitution.classListHeading',
    defaultMessage: '{placeholder} → Formatted Class List',
    description:
      'Heading in the Substitution Details panel of the Preview prompts dialog. {placeholder} is a prompt placeholder; it is not translated.',
  },
  substitutionClassListBody: {
    id: 'configuration.promptPreview.substitution.classListBody',
    defaultMessage:
      'This is the class list with descriptions that gets inserted into the classification prompt. The LLM uses this to classify document pages.',
    description: 'Explanation under the class-list heading of the Substitution Details panel of the Preview prompts dialog.',
  },
  substitutionAttributesHeading: {
    id: 'configuration.promptPreview.substitution.attributesHeading',
    defaultMessage: '{placeholder} → Class List with Schema Attribute Names (opt-in)',
    description:
      'Heading in the Substitution Details panel of the Preview prompts dialog. {placeholder} is a prompt placeholder; it is not translated.',
  },
  substitutionAttributesBody: {
    id: 'configuration.promptPreview.substitution.attributesBody',
    defaultMessage:
      "<strong>Optional placeholder.</strong> Expands to each class's name, description, <em>and</em> the names of its schema attributes (extraction fields). Useful for disambiguating classes with similar names but different extraction schemas. Only materialized into the prompt when the template references it — token cost stays unchanged for users who don't use it. Per-class attribute counts are soft-capped at {cap} with a <code>{marker}</code> truncation marker. See <link>issue #262</link> for context.",
    description:
      'Explanation under the attribute-names heading of the Substitution Details panel of the Preview prompts dialog. {cap} is a number and {marker} the literal truncation marker, which is not translated. <link> is a link to a GitHub issue.',
  },
});

/** Renders a `<code>...</code>` element value. */
const code = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;
/** Renders a `<strong>...</strong>` element value. */
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;
/** Renders an `<em>...</em>` element value. */
const em = (chunks: React.ReactNode[]): React.JSX.Element => <em>{chunks}</em>;

/** The issue the opt-in class-and-attribute listing came from. */
const ISSUE_262_URL = 'https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/262';

// ─── Types ───────────────────────────────────────────────────────────────────

interface ClassSchema {
  $id?: string;
  'x-aws-idp-document-type'?: string;
  type?: string;
  description?: string;
  properties?: Record<string, PropertySchema>;
  [key: string]: unknown;
}

interface PropertySchema {
  type?: string;
  description?: string;
  properties?: Record<string, PropertySchema>;
  items?: PropertySchema;
  [key: string]: unknown;
}

interface StepConfig {
  system_prompt?: string;
  task_prompt?: string;
  model?: string;
  [key: string]: unknown;
}

interface PromptPreviewProps {
  /** Merged configuration values (complete config: default + custom) */
  formValues: Record<string, unknown>;
}

// ─── Constants ───────────────────────────────────────────────────────────────

/** Processing steps available for prompt preview.
 *
 * `classification_splitting` and `classification_section` are the two halves
 * of `classification.strategy: split_then_classify`. They are listed unconditionally here
 * and FILTERED at render time (see `availableSteps`), because a step that is not
 * reachable under the current configuration would otherwise render an empty
 * prompt — which reads as a broken preview rather than as an inapplicable
 * option.
 */
const STEPS = [
  { value: 'classification', label: messages.stepClassification },
  { value: 'classification_splitting', label: messages.stepClassificationSplitting },
  { value: 'classification_section', label: messages.stepClassificationSection },
  { value: 'extraction', label: messages.stepExtraction },
  { value: 'confidence', label: messages.stepConfidence },
  { value: 'summarization', label: messages.stepSummarization },
] as const;

type StepName = (typeof STEPS)[number]['value'];

/** Every step that reads the classification config. */
const CLASSIFICATION_STEPS: StepName[] = ['classification', 'classification_splitting', 'classification_section'];

// Geometry modes in which the model is asked to emit bounding boxes (mirrors
// idp_common.extraction.prompt_assembly.geometry_requires_llm_boxes).
const LLM_BOX_GEOMETRY_MODES = ['llm', 'llm_grounded'];

// Splice the bbox block before the first document/cache-point marker so runtime
// document sections stay after it (mirrors the Python _append_bbox_block).
const BBOX_SPLICE_MARKERS = ['<<CACHEPOINT>>', '<document-image>', '{DOCUMENT_IMAGE}'];

function appendBboxBlock(core: string, bboxBlock: string): string {
  if (!core || !bboxBlock) return core;
  if (core.includes('spatial-localization')) return core;
  const block = bboxBlock.replace(/^\n+|\n+$/g, '');
  for (const marker of BBOX_SPLICE_MARKERS) {
    const idx = core.indexOf(marker);
    if (idx !== -1) return core.slice(0, idx) + block + BLANK_LINE + core.slice(idx);
  }
  return core.replace(/\s+$/, '') + BLANK_LINE + block + NEWLINE;
}

// ─── Classification prompt resolution ────────────────────────────────────────
//
// ⚠️ This is a TypeScript reimplementation of Python prompt assembly, so it can
// drift from what is actually sent. Each helper below names the function it
// mirrors; both live in `lib/idp_common_pkg/idp_common/classification/` —
// `service.py` (`_stage_prompt`, `_apply_modality_to_prompt`, `_strip_placeholder`)
// and `class_confidence.py` (`append_class_confidence_block`, `_SPLICE_MARKERS`,
// `resolve_top_k`). **Change one, change the other**, and prefer adding a case to
// the tests beside this file over reasoning about whether they still agree.
//
// The preview has to do all three, because
// the prompt a classification call actually sends is a function of FOUR settings
// (granularity, strategy, modality, confidence.mode) and showing the raw
// task prompt means showing a prompt that will not be sent —
// which is worse than showing nothing, since it looks authoritative.

/** Splice markers for the class-confidence block (mirrors class_confidence._SPLICE_MARKERS). */
const CLASS_CONFIDENCE_MARKERS = ['<<CACHEPOINT>>', '<document-ocr-data>', '{DOCUMENT_TEXT}'];
const CLASS_CONFIDENCE_BLOCK_MARKER = '<class-confidence>';

/** Mirrors `class_confidence.append_class_confidence_block`. Idempotent. */
export function appendClassConfidenceBlock(core: string, block: string, topK: number | null): string {
  if (!core || !block) return core;
  if (core.includes(CLASS_CONFIDENCE_BLOCK_MARKER)) return core;
  const rendered = topK === null ? block : block.replace(/\{TOP_K_CANDIDATES\}/g, String(topK));
  const trimmed = rendered.replace(/^\n+|\n+$/g, '');
  for (const marker of CLASS_CONFIDENCE_MARKERS) {
    const idx = core.indexOf(marker);
    if (idx !== -1) return core.slice(0, idx) + trimmed + BLANK_LINE + core.slice(idx);
  }
  return core.replace(/\s+$/, '') + BLANK_LINE + trimmed + NEWLINE;
}

/** Mirrors `resolve_top_k`: never above the class count, never below 2. */
export function resolveTopK(configured: number, numClasses: number): number {
  if (numClasses <= 0) return Math.max(2, configured);
  return Math.max(2, Math.min(configured, numClasses));
}

/** The three classification calls the preview can show. */
export type ClassificationStep = 'classification' | 'classification_splitting' | 'classification_section';

/** The dict at `path` under `root`, or `{}`. */
function objAt(root: Record<string, unknown>, ...path: string[]): Record<string, unknown> {
  let node: unknown = root;
  for (const key of path) {
    node = node && typeof node === 'object' ? (node as Record<string, unknown>)[key] : undefined;
  }
  return node && typeof node === 'object' ? (node as Record<string, unknown>) : {};
}

/**
 * The prompt pair, model and composed task prompt one classification call sends
 * (config format 0.9: every setting sits inside the call that uses it).
 *
 * Mirrors `_stage_prompt`, `_call` and `_class_confidence_prompt` in
 * `classification/service.py`. Section classification is not
 * granularity-dependent — it is always one call about one section's pages —
 * while splitting and the combined call both are. Each call applies its OWN modality
 * and, for the two class-assigning calls, its own confidence block.
 *
 * A cleared stage prompt previews empty: the service then sends the shipped
 * default, which this form does not hold.
 */
export function resolveClassificationStepPrompt(
  cls: Record<string, unknown>,
  step: ClassificationStep,
  numClasses: number,
): { system_prompt: string; task_prompt: string; model: string } {
  let reader: Record<string, unknown>;
  let call: Record<string, unknown>;
  let system: string;
  let task: string;
  let isPacket = false;
  if (step === 'classification_section') {
    call = objAt(cls, 'split_then_classify', 'section_classification', 'llm');
    system = String(call.system_prompt ?? '');
    task = String(call.task_prompt ?? '');
  } else {
    reader = step === 'classification_splitting' ? objAt(cls, 'split_then_classify', 'splitting', 'llm') : objAt(cls, 'combined');
    call = step === 'classification_splitting' ? reader : objAt(reader, 'llm');
    isPacket = String(reader.granularity ?? 'page') === 'packet';
    const prompts = objAt(reader, isPacket ? 'packet' : 'page');
    system = String(prompts.system_prompt ?? '');
    task = String(prompts.task_prompt ?? '');
  }

  // The modality rewrite runs BEFORE the confidence splice for the same reason
  // it does in Python: the splice positions its block relative to the document
  // markers, and moving placeholders afterwards could carry content across one.
  task = applyModalityToPrompt(task, objAt(call, 'modality'));

  // Splitting reports no class, so there is nothing to be confident about.
  // `topk` is the model default, so an absent key previews the block the service
  // WILL send.
  if (step !== 'classification_splitting') {
    const conf = objAt(call, 'confidence');
    const confMode = String(conf.mode ?? 'topk');
    if (confMode !== 'off') {
      // Section classification returns one class, so it takes the PAGE-shaped
      // block; only a combined packet call gets the per-segment one.
      if (confMode === 'topk') {
        const block = String((isPacket ? conf.task_prompt_topk_packet : '') || conf.task_prompt_topk || '');
        task = appendClassConfidenceBlock(task, block, resolveTopK(Number(conf.top_k_candidates ?? 3), numClasses));
      } else {
        const block = String((isPacket ? conf.task_prompt_verbalized_packet : '') || conf.task_prompt_verbalized || '');
        task = appendClassConfidenceBlock(task, block, null);
      }
    }
  }
  return { system_prompt: system, task_prompt: task, model: String(call.model ?? '') };
}

/**
 * Mirrors `_apply_modality_to_prompt`. An UNSET flag changes nothing — it is
 * inferred from the placeholders, so the prompt already agrees with it. Only an
 * explicit flag rewrites.
 */
export function applyModalityToPrompt(prompt: string, modality: Record<string, unknown>): string {
  let out = prompt;
  const pairs: Array<[unknown, string, string]> = [
    [modality.text, '{DOCUMENT_TEXT}', 'document-ocr-data'],
    [modality.images, '{DOCUMENT_IMAGE}', 'document-image'],
  ];
  for (const [raw, placeholder, element] of pairs) {
    if (raw === undefined || raw === null || raw === '') continue;
    const on = raw === true || raw === 'true' || raw === 1 || raw === '1';
    const present = out.includes(placeholder);
    if (on && !present) {
      out = [out.replace(/\s+$/, ''), '', `<${element}>`, placeholder, `</${element}>`, ''].join(NEWLINE);
    } else if (!on && present) {
      // Removes every occurrence, as `strip_placeholder` does: each wrapped one
      // with its element when that element held nothing else (so an empty tag pair
      // announcing a switched-off modality is not left in), then any bare ones.
      const wrapped = new RegExp(
        `[ \\t]*<${element}>\\s*${placeholder.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*</${element}>[ \\t]*\\n?`,
        'gi',
      );
      out = out.replace(wrapped, '').split(placeholder).join('');
    }
  }
  return out;
}

// ─── Tool-use constants (mirror the Python that puts them on the wire) ───────

/**
 * The forced-tool name. Mirrors
 * ``idp_common.extraction.forced_tool.EXTRACTION_TOOL_NAME`` — stable there
 * because it is part of the prompt-cache prefix, so it is safe to pin here.
 */
export const EXTRACTION_TOOL_NAME = 'emit_extracted_fields';

/**
 * The tool description sent with the toolSpec. Copied verbatim from
 * ``idp_common.extraction.forced_tool._TOOL_DESCRIPTION``: it is prompt text the
 * model reads, so showing an approximation of it would defeat the point of the
 * preview. The Tool Schema tab shows it, English by design (docs/web-ui.md, "What stays
 * English"), so its name is not ALL-CAPS and the string-debt gate counts it.
 */
export const extractionToolDescription =
  "Return the extracted values as the TOP-LEVEL properties of this tool's input, " +
  'exactly as the schema declares them. Do NOT nest them under a wrapper key ' +
  "such as 'fields', 'data' or 'result'. Every value must come from the document " +
  'itself; use null for a field the document does not contain. Do not invent ' +
  'values and do not add properties the schema does not define.';

/**
 * Schema-DOCUMENT keywords stripped before a schema may travel as a
 * ``toolSpec.inputSchema``. Mirrors
 * ``idp_common.bedrock.tool_schema._DOCUMENT_METADATA_KEYS``, which exists
 * because Bedrock meta-validates ``$id`` as a URI-reference and an IDP class
 * sets it to the class NAME — so ``$id: "Policy Application Form"`` rejects the
 * whole request.
 */
const TOOL_DOCUMENT_METADATA_KEYS: readonly string[] = [ID_FIELD, SCHEMA_FIELD, '$anchor', '$comment', 'id'];

/**
 * The property-name pattern Bedrock enforces on ``toolSpec.inputSchema`` keys.
 * Mirrors ``idp_common.bedrock.tool_schema.TOOL_PROPERTY_NAME_PATTERN``.
 */
const TOOL_PROPERTY_NAME_PATTERN = /^[a-zA-Z0-9_.-]{1,64}$/;

/** The same pattern as the notes print it. */
const TOOL_PROPERTY_NAME_PATTERN_TEXT = TOOL_PROPERTY_NAME_PATTERN.source;

/** The forced-tool section's name as the settings form shows it (its `sectionLabel` in patterns/unified/template.yaml, without "(experimental)"). */
export const FORCED_TOOL_SETTING = String(messages.settingForcedTool.defaultMessage);

/**
 * The label the backend prefixes to the restated schema (agentic_idp._build_system_prompt). The System
 * Prompt tab shows it, English by design (docs/web-ui.md, "What stays English"), so its name is not
 * ALL-CAPS and the string-debt gate counts it.
 */
const expectedSchemaLabel = 'Expected Schema:';

/**
 * Placeholder → the icon and message of the marker shown in its place. The marker
 * is rendered as `<icon> [<message>]`: `HighlightedPrompt` finds markers by the icon
 * and the brackets, so neither is part of the translated text.
 */
const DOCUMENT_PLACEHOLDER_MARKERS: Record<string, { icon: string; message: MessageDescriptor }> = {
  DOCUMENT_TEXT: { icon: '📄', message: messages.placeholderDocumentText },
  DOCUMENT_IMAGE: { icon: '🖼️', message: messages.placeholderDocumentImage },
  EXTRACTION_RESULTS: { icon: '📊', message: messages.placeholderExtractionResults },
  OCR_TEXT_CONFIDENCE: { icon: '🔍', message: messages.placeholderOcrTextConfidence },
  EXPECTED_VALUE: { icon: '✅', message: messages.placeholderExpectedValue },
  ACTUAL_VALUE: { icon: '📝', message: messages.placeholderActualValue },
  FEW_SHOT_EXAMPLES: { icon: '📚', message: messages.placeholderFewShotExamples },
};

// ─── Utility functions ───────────────────────────────────────────────────────

/**
 * Get the class identifier from a schema object.
 */
function getClassId(schema: ClassSchema): string {
  return schema.$id || schema['x-aws-idp-document-type'] || 'unknown';
}

/**
 * Clean JSON Schema by removing IDP custom fields (x-aws-idp-*) for display.
 * Mirrors the Python _clean_schema_for_prompt() logic in extraction/service.py.
 */
function cleanSchemaForPrompt(schema: Record<string, unknown>): Record<string, unknown> {
  const cleaned: Record<string, unknown> = {};

  for (const [key, value] of Object.entries(schema)) {
    if (key.startsWith('x-aws-idp-')) continue;

    if (value && typeof value === 'object' && !Array.isArray(value)) {
      cleaned[key] = cleanSchemaForPrompt(value as Record<string, unknown>);
    } else if (Array.isArray(value)) {
      cleaned[key] = value.map((item) => (item && typeof item === 'object' ? cleanSchemaForPrompt(item as Record<string, unknown>) : item));
    } else {
      cleaned[key] = value;
    }
  }

  return cleaned;
}

/**
 * Recursively drop the schema-DOCUMENT metadata keys the backend removes before
 * sending a schema as a toolSpec. Mirrors
 * ``idp_common.bedrock.tool_schema.strip_non_wire_keywords`` — including its two
 * subtleties: keys INSIDE ``properties`` are user-authored field names and keys
 * INSIDE ``$defs`` are user-authored definition names, so a field or a group
 * legitimately named ``id`` must survive (only their BODIES are stripped).
 */
function stripToolDocumentMetadata(node: unknown): unknown {
  if (Array.isArray(node)) return node.map((item) => stripToolDocumentMetadata(item));
  if (!node || typeof node !== 'object') return node;

  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(node as Record<string, unknown>)) {
    if (TOOL_DOCUMENT_METADATA_KEYS.includes(key)) continue;
    if ((key === 'properties' || key === DEFS_FIELD) && value && typeof value === 'object' && !Array.isArray(value)) {
      const named: Record<string, unknown> = {};
      for (const [name, sub] of Object.entries(value as Record<string, unknown>)) {
        named[name] = stripToolDocumentMetadata(sub);
      }
      out[key] = named;
      continue;
    }
    out[key] = stripToolDocumentMetadata(value);
  }
  return out;
}

/**
 * The ``inputSchema.json`` a forced extraction tool would carry for this class.
 *
 * Mirrors the two transforms the backend applies that CAN be reproduced in the
 * browser — the ``x-aws-idp-*`` strip (shared with the prose schema) and the
 * document-metadata strip — plus ``build_extraction_tool_config``'s explicit
 * ``type: "object"`` at the root.
 *
 * Deliberately does NOT reproduce ``sanitize_tool_schema``'s property RENAMING.
 * Porting that algorithm (illegal chars → ``_``, 64-char truncation,
 * deterministic collision suffixes) would put a second implementation of a
 * reversible mapping in a second language, and a preview that showed the wrong
 * sanitized spelling would be worse than one that shows the authored name and
 * says renaming happens. So the caller states it instead — see
 * ``invalidToolPropertyNames``.
 */
export function toolInputSchemaFor(schema: ClassSchema): Record<string, unknown> {
  const cleaned = stripToolDocumentMetadata(cleanSchemaForPrompt(schema as Record<string, unknown>)) as Record<string, unknown>;
  const rooted = cleaned.type === 'object' ? cleaned : { ...cleaned, type: 'object' };
  return annotateRefTypes(rooted);
}

/**
 * Mirror of ``tool_schema._annotate_ref_types``: every ``$ref`` node without a
 * ``type`` gains the referenced definition's ``type`` (string-typed definitions
 * only). The backend adds these on the wire as belt-and-braces for #783, so the
 * Tool Schema tab and its token total must show them too. Definition names are
 * matched as authored here because this mirror does not rename them (see the
 * note above) — the annotation is the same either way.
 */
function annotateRefTypes(schema: Record<string, unknown>): Record<string, unknown> {
  const defs = schema[DEFS_FIELD];
  if (!defs || typeof defs !== 'object' || Array.isArray(defs)) return schema;
  const defsRec = defs as Record<string, unknown>;
  const targetOf = (ref: unknown): string | null => {
    if (typeof ref !== 'string' || !ref.startsWith(`#/${DEFS_FIELD}/`)) return null;
    const rest = ref.slice(`#/${DEFS_FIELD}/`.length);
    if (rest.includes('/')) return null;
    try {
      return decodeURIComponent(rest).replace(/~1/g, '/').replace(/~0/g, '~');
    } catch {
      return rest;
    }
  };
  const walk = (node: unknown): unknown => {
    if (Array.isArray(node)) return node.map(walk);
    if (!node || typeof node !== 'object') return node;
    const rec = node as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(rec)) {
      if (key === 'properties' && value && typeof value === 'object' && !Array.isArray(value)) {
        out[key] = Object.fromEntries(Object.entries(value as Record<string, unknown>).map(([k, v]) => [k, walk(v)]));
      } else {
        out[key] = walk(value);
      }
    }
    const target = targetOf(rec.$ref);
    if (target !== null && !('type' in rec)) {
      const def = defsRec[target];
      if (def && typeof def === 'object' && !Array.isArray(def) && typeof (def as Record<string, unknown>).type === 'string') {
        out.type = (def as Record<string, unknown>).type;
      }
    }
    return out;
  };
  return walk(schema) as Record<string, unknown>;
}

/**
 * Dotted paths of property names Bedrock would reject as toolSpec keys, so the
 * preview can say HOW MANY names get rewritten without claiming to know what
 * they are rewritten to.
 *
 * Mirrors ``idp_common.bedrock.tool_schema.find_invalid_property_names``: a
 * read-only predicate over the same subschema keywords, at every depth (Bedrock
 * checks only the top level today, but the backend sanitizes recursively and
 * depending on a validator staying shallow is not a contract).
 */
export function invalidToolPropertyNames(schema: unknown, path = ''): string[] {
  if (!schema || typeof schema !== 'object' || Array.isArray(schema)) return [];
  const bad: string[] = [];
  for (const [key, value] of Object.entries(schema as Record<string, unknown>)) {
    if (key === 'properties' && value && typeof value === 'object' && !Array.isArray(value)) {
      for (const [propName, propSchema] of Object.entries(value as Record<string, unknown>)) {
        const here = path ? `${path}.${propName}` : propName;
        if (!TOOL_PROPERTY_NAME_PATTERN.test(propName)) bad.push(here);
        bad.push(...invalidToolPropertyNames(propSchema, here));
      }
    } else if (key === 'items') {
      bad.push(...invalidToolPropertyNames(value, `${path}[]`));
    } else if (key === DEFS_FIELD && value && typeof value === 'object' && !Array.isArray(value)) {
      for (const [defName, defSchema] of Object.entries(value as Record<string, unknown>)) {
        const here = `${DEFS_FIELD}/${defName}`;
        // A definition NAME is rewritten too: Bedrock accepts any spelling, but
        // Sonnet 5 does not resolve a `$ref` pointer containing a space (#783),
        // so the backend renames it and the count must include it.
        if (!TOOL_PROPERTY_NAME_PATTERN.test(defName)) bad.push(here);
        bad.push(...invalidToolPropertyNames(defSchema, here));
      }
    } else if (['anyOf', 'allOf', 'oneOf', 'prefixItems'].includes(key) && Array.isArray(value)) {
      for (const branch of value) bad.push(...invalidToolPropertyNames(branch, path));
    }
  }
  return bad;
}

/**
 * Format class names and descriptions for classification prompts.
 * Mirrors the Python _format_classes_list() logic in classification/service.py.
 */
function formatClassNamesAndDescriptions(classes: ClassSchema[]): string {
  return classes
    .map((cls) => {
      const name = getClassId(cls);
      const description = cls.description || '';
      return name + CLASS_LIST_DESCRIPTION_OPEN + description + CLASS_LIST_DESCRIPTION_CLOSE;
    })
    .join('\n');
}

/**
 * Soft cap on the number of schema attribute names emitted per class.
 * Must mirror ``ClassificationService.MAX_ATTRIBUTES_PER_CLASS`` in the
 * Python backend.
 */
const MAX_ATTRIBUTES_PER_CLASS = 50;

/**
 * Hard ceiling on names the walk itself builds. Must mirror
 * ``ClassificationService._MAX_WALK_NAMES``: dereferencing lets a non-cyclic
 * ``$defs`` DAG be re-entered on every sibling branch, so a small schema can
 * expand combinatorially and the soft cap above (applied to the RESULT) never
 * sees it.
 */
const MAX_WALK_NAMES = 10 * MAX_ATTRIBUTES_PER_CLASS;

/**
 * Resolve a local ``#/$defs/<name>`` ``$ref`` against the class schema.
 *
 * Mirrors ``deref_schema`` in ``idp_common/config/schema_utils.py``: sibling
 * keys on the referencing node win over the definition's, ``$ref`` chains are
 * followed, and anything unresolvable (remote ``$ref``, dangling name, cycle)
 * is returned as-is so the preview degrades rather than throwing.
 */
function derefSchema(node: PropertySchema, root: ClassSchema, seen: Set<string> = new Set()): PropertySchema {
  if (!node || typeof node !== 'object') return {};
  const ref = node[REF_FIELD];
  if (typeof ref !== 'string') return node;

  const prefix = `#/${DEFS_FIELD}/`;
  if (!ref.startsWith(prefix)) return node;
  if (seen.has(ref)) return node;
  seen.add(ref);

  const defs = root[DEFS_FIELD] as Record<string, PropertySchema> | undefined;
  const target = defs?.[ref.slice(prefix.length)];
  if (!target || typeof target !== 'object') return node;

  const { [REF_FIELD]: _dropped, ...siblings } = node;
  const merged = { ...target, ...siblings } as PropertySchema;
  return REF_FIELD in target ? derefSchema(merged, root, seen) : merged;
}

/**
 * Recursively walk a JSON Schema ``properties`` object and yield a flat
 * list of dotted-path attribute names.
 *
 * Mirrors ``ClassificationService._get_attribute_names_for_class`` in the
 * Python backend:
 *   - Flat scalars surface by their property name.
 *   - Nested ``object`` properties are flattened to dotted paths
 *     (e.g. ``borrower.address.zip``).
 *   - Arrays of objects are unwrapped — item-properties are surfaced as
 *     ``parent.child`` (no ``[]`` indexing).
 *   - Scalar arrays surface by their parent name only.
 *   - Groups and list-item shapes behind a local ``$ref`` into ``$defs``
 *     (what the schema editor emits) are dereferenced first, so a ``$ref``
 *     group contributes its child names exactly like an inline one. Without
 *     this the preview shows a bare ``Signatures`` while the prompt the model
 *     actually receives contains ``Signatures.Signature-of-taxpayer1``.
 *   - A ``$ref`` already entered on the current branch is emitted as a leaf
 *     rather than re-entered, so a recursive ``$defs`` terminates.
 */
/** String spellings pydantic coerces to a bool, so a hand-edited YAML `enabled: yes` is read the same way here. */
const PYDANTIC_TRUE_STRINGS = ['true', 'yes', 'on', '1', 't', 'y'];
const PYDANTIC_FALSE_STRINGS = ['false', 'no', 'off', '0', 'f', 'n'];

/**
 * Read a config flag the way pydantic would, with an explicit default for an
 * ABSENT key.
 *
 * `whenAbsent` is a required argument on purpose: `forced_tool.enabled` defaults
 * FALSE while `agentic.restate_schema_in_system_prompt` defaults TRUE, so a
 * missing key means the OPPOSITE thing in the two cases. A single truthiness
 * test — which is what this replaced — silently gets the second one wrong, and
 * the wrong answer there is "the preview under-reports the prompt by ~40%".
 * A value that is neither a recognised true nor a recognised false spelling
 * falls back to the default rather than to `false`, for the same reason.
 */
const boolish = (value: unknown, whenAbsent: boolean): boolean => {
  if (value === undefined || value === null) return whenAbsent;
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value !== 0;
  if (typeof value === 'string') {
    const s = value.trim().toLowerCase();
    if (PYDANTIC_TRUE_STRINGS.includes(s)) return true;
    if (PYDANTIC_FALSE_STRINGS.includes(s)) return false;
    return whenAbsent;
  }
  return whenAbsent;
};

/**
 * The effective extraction mode. Mirrors
 * ``ExtractionConfig.reconcile_mode_and_agentic``: ``mode`` is authoritative
 * when present, and a legacy config that omits it has the mode inferred from
 * ``agentic.enabled``. Everything mode-dependent below goes through this, so
 * "Simple" and "Advanced" mean in the preview exactly what they mean server-side.
 */
export const extractionModeOf = (formValues: Record<string, unknown> | null | undefined): 'simple' | 'advanced' => {
  const extraction = (formValues?.extraction as Record<string, unknown>) || {};
  const raw = extraction.mode;
  if (typeof raw === 'string' && raw.trim()) return raw.trim().toLowerCase() === 'advanced' ? 'advanced' : 'simple';
  const agentic = (extraction.agentic as Record<string, unknown>) || {};
  return boolish(agentic.enabled, false) ? 'advanced' : 'simple';
};

/**
 * Whether a Simple + `integrated` section on this class is scored in a SEPARATE
 * pass at run time. Mirrors ``ExtractionService._simple_integrated_list_downgrade``:
 * Simple mode, confidence.mode integrated, the class declares a top-level array
 * (or is multi-instance, whose ``instances`` wrapper is one), and neither opt-out
 * is set — a per-class task-prompt override or ``x-aws-idp-allow-integrated-lists``.
 * The backend then sends the PLAIN extraction prompt, so the preview must too.
 */
export const simpleIntegratedDowngraded = (
  formValues: Record<string, unknown> | null | undefined,
  selectedClass: Record<string, unknown> | null | undefined,
): boolean => {
  const extraction = (formValues?.extraction as Record<string, unknown>) || {};
  const confidence = (extraction.confidence as Record<string, unknown>) || {};
  if (String(confidence.mode ?? 'separate') !== 'integrated') return false;
  if (confidence.enabled !== undefined && !boolish(confidence.enabled, true)) return false;
  if (extractionModeOf(formValues) !== 'simple') return false;
  if (!selectedClass) return false;
  if (selectedClass[X_AWS_IDP_EXTRACTION_TASK_PROMPT]) return false;
  if (boolish(selectedClass[X_AWS_IDP_ALLOW_INTEGRATED_LISTS], false)) return false;
  if (boolish(selectedClass[X_AWS_IDP_MULTI_INSTANCE], false)) return true;
  const props = (selectedClass.properties as Record<string, unknown> | undefined) || {};
  return Object.values(props).some((s) => s && typeof s === 'object' && (s as Record<string, unknown>).type === 'array');
};

/**
 * The class's own extraction prompts, as the backend resolves them for this class.
 *
 * - `task`: `x-aws-idp-extraction-task-prompt`. When set it REPLACES the configured
 *   prompt wholesale on every path — `ExtractionService._build_extraction_content`
 *   (Simple, and the single-agent Advanced content) and `_agentic_task_prompt`
 *   (the Advanced shards) both take it ahead of `select_extraction_task_prompt`,
 *   so the integrated-confidence variants are not chosen and no bounding-box block
 *   is appended to it. It is sent as written.
 * - `system`: `x-aws-idp-extraction-system-prompt`, which replaces
 *   `extraction.system_prompt` in SIMPLE mode only. The agentic path discards the
 *   system prompt `_build_extraction_content` returns and sends its own, so in
 *   Advanced mode the class key is unused; `systemUnused` reports that case so the
 *   preview can say so rather than show it.
 *
 * Python's `or` is the precedence rule on both sides, so an empty string falls back
 * to the configured prompt. Pass the class from the comment-stripped config: a class
 * prompt holding only `{# ... #}` comments is empty by the time the backend reads it.
 */
export const classExtractionPromptsFor = (
  formValues: Record<string, unknown> | null | undefined,
  selectedClass: Record<string, unknown> | null | undefined,
): { task: string; system: string; systemUnused: boolean } => {
  const take = (key: string): string => {
    const value = selectedClass?.[key];
    return typeof value === 'string' ? value : '';
  };
  const task = take(X_AWS_IDP_EXTRACTION_TASK_PROMPT);
  const system = take(X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT);
  const simple = extractionModeOf(formValues) === 'simple';
  return { task, system: simple ? system : '', systemUnused: !simple && system !== '' };
};

/**
 * The model the Extraction step calls for this class. Mirrors
 * `ExtractionService._invoke_extraction_model` (and the shard plan, which resolves it
 * the same way): `x-aws-idp-extraction-model` on the class wins over
 * `extraction.model`, on the Simple and Advanced paths alike, with Python's `or` as
 * the precedence rule, so an empty string falls back. `fromClass` says which one won.
 * It is deliberately not the section's `extraction_model_overridden` metadata, which
 * is keyed on the key's presence (`is not None`), so an empty override reads as
 * overridden there while the model that runs is `extraction.model`.
 *
 * Extraction only. The Confidence Assessment step calls `extraction.confidence.model`
 * for every class: the only per-class confidence key,
 * `x-aws-idp-confidence-escalation-model`, picks the model the self-healing ladder
 * escalates to, not the one the step sends this prompt to.
 */
export const extractionModelFor = (
  formValues: Record<string, unknown> | null | undefined,
  selectedClass: Record<string, unknown> | null | undefined,
): { model: string; fromClass: boolean } => {
  const own = selectedClass?.[X_AWS_IDP_EXTRACTION_MODEL];
  if (typeof own === 'string' && own !== '') return { model: own, fromClass: true };
  const extraction = (formValues?.extraction as Record<string, unknown>) || {};
  return { model: String(extraction.model ?? ''), fromClass: false };
};

/**
 * Whether the step's system prompt is the agent's built-in one: the Extraction step in
 * Advanced mode. The agentic path passes no system prompt to `structured_output`, so
 * `agentic_idp.SYSTEM_PROMPT` is sent and `extraction.system_prompt` is not (the
 * backend's own estimate, `_prompt_overhead_tokens`, counts the built-in prompt there
 * and the configured one only in Simple mode). The preview does not copy that constant,
 * so it says it is not displayed and leaves it out of the token total rather than
 * presenting the configured prompt as sent.
 */
export const usesBuiltInSystemPrompt = (formValues: Record<string, unknown> | null | undefined, selectedStep: string): boolean =>
  selectedStep === 'extraction' && extractionModeOf(formValues) === 'advanced';

/** The markers whose presence means a class prompt asks for confidence itself (service._INTEGRATED_CONFIDENCE_MARKERS). */
const INTEGRATED_CONFIDENCE_MARKERS = ['<confidence-assessment>', 'provide_field_assessment', 'extraction_with_confidence'];

/**
 * Whether a class task prompt can cost this class its inline confidence under
 * integrated confidence, and in which mode — the standalone Assessment step then
 * scores the class, a second inference. `null` when it cannot.
 *
 * - `'advanced'` mirrors the warning in `ExtractionService._agentic_task_prompt`:
 *   `agentic.integrated_confidence_strategy` `two_step` (the default; blank also
 *   means it, as the pydantic validator normalizes) and a class prompt carrying
 *   none of the confidence markers. Under `single_shot` and `topk` the tool
 *   schema carries the confidence fields, so no fallback applies. Even then the
 *   agent may call `provide_field_assessment` on its own.
 * - `'simple'`: a class prompt replaces the 1S-TopK prompt and is the list
 *   downgrade's opt-out, so integrated stays on; inline confidence is read only
 *   from a response in the TopK candidate format, and a flat response leaves the
 *   standalone Assessment step to run (`_split_inline_confidence`, shape 2). The
 *   backend decides that from the RESPONSE, not the prompt, and logs nothing, so
 *   this is returned for every Simple class prompt and the note is conditional.
 */
export const classPromptConfidenceFallback = (
  formValues: Record<string, unknown> | null | undefined,
  classTaskPrompt: string,
): 'advanced' | 'simple' | null => {
  if (!classTaskPrompt) return null;
  const extraction = (formValues?.extraction as Record<string, unknown>) || {};
  const confidence = (extraction.confidence as Record<string, unknown>) || {};
  if (String(confidence.mode ?? 'separate') !== 'integrated') return null;
  if (!boolish(confidence.enabled, true)) return null;
  if (extractionModeOf(formValues) === 'simple') return 'simple';
  const agentic = (extraction.agentic as Record<string, unknown>) || {};
  const strategy =
    String(agentic.integrated_confidence_strategy ?? '')
      .trim()
      .toLowerCase() || 'two_step';
  if (strategy !== 'two_step') return null;
  return INTEGRATED_CONFIDENCE_MARKERS.some((m) => classTaskPrompt.includes(m)) ? null : 'advanced';
};

/**
 * The server-side schema transforms this browser-side preview cannot show, plus
 * the two config-derived blocks it now reconstructs.
 *
 * Exported and pure so it can be tested without mounting the whole preview. The
 * alert's only job is to be *accurate* about what the model receives, so a wrong
 * bullet is worse than no bullet — and the step- and mode-dependence below is
 * exactly the kind of detail that drifts silently:
 *
 * - `wrapped` applies to BOTH stages: `ExtractionService._get_class_schema` and
 *   `AssessmentService._get_class_schema` each wrap independently from config.
 * - `probe` applies to the EXTRACTION step ONLY, in BOTH modes. Simple mode adds
 *   it in `ExtractionService._build_wire_schema`; Advanced mode adds it to the
 *   transport model of the single-agent call in
 *   `ExtractionService._agentic_probe_model`, and to every shard's model in
 *   `ExtractionService._agentic_shard_model` when a section is split into
 *   page-range shards (#772). A shard counts only its own pages, so the section
 *   reports the largest shard answer as a lower bound, and the preview cannot know
 *   whether a section will be sharded (that depends on its size), so the bullet
 *   says both. Claiming it on the confidence step
 *   (assessment wraps but never augments) would state something false. It applies
 *   to every class when detection is on, not just a flagged one, which is why it
 *   comes from the config rather than the class.
 * - `forcedTool` is Simple-only: the forced toolConfig is built in the non-agentic
 *   branch of `_invoke_extraction_model`, and Advanced already sends the schema as
 *   the Strands tool. Assessment never sends a forced tool at all. It is ALSO
 *   model-dependent — see `modelCanBeForced`.
 * - `restatesSchema` is Advanced-only and DEFAULTS TRUE — see `boolish`.
 */

// Whether a forced `toolChoice` actually reaches this model. Mirrors the backend
// gate pair (idp_common/bedrock/client.py::supports_tool_config +
// supports_forced_tool_choice, and forced_tool.should_force_tool, which skips for
// all three cases below and records the reason in the section metadata).
//
// This matters to a PREVIEW specifically. When the backend skips forcing, it falls
// back to the prose schema silently and correctly — but the preview would still
// render a "Tool Schema" tab asserting a `toolChoice` will be sent, and fold the
// toolSpec's tokens into the displayed input-token estimate. Both are then wrong for
// that model, and a token estimate that is wrong in the optimistic direction is the
// kind a user only discovers from a bill.
//
// Three reasons a model is excluded, and they are not the same reason:
//   * LambdaHook  — posts a Converse-shaped payload to a customer-owned Lambda,
//                   which need not implement tool use at all.
//   * GPT-5.x     — served by the bedrock-mantle Responses API, which has its own
//                   tools schema and takes no Converse toolConfig.
//   * Opus 5.5 and
//     Sonnet 5.5  — take a toolConfig and answer `toolChoice: auto` normally, but
//                   reject `any`/`tool` with a 400. The only ones here that fail on
//                   FORCING rather than on tool use. Sonnet 5.5 verified live on
//                   Converse (us.anthropic.claude-sonnet-5-5, us-east-1,
//                   2026-10-14) with the same three requests and the identical
//                   ValidationException.
//
// ⚠️ The checks below are SUBSTRING tests, so the two 5.5 ids must be matched
// explicitly: 'claude-sonnet-5' is a substring of 'claude-sonnet-5-5' but not the
// reverse, and Sonnet 5 and Opus 5 DO accept forcing — so neither family's answer
// can be read off the other's.
//
// Claude Haiku 5.5 is deliberately NOT a further exclusion. It shares both 5.5
// models' sampling-parameter surface and effort control, so "another 5.5 model" is
// the natural guess — but it accepts both forcing modes and emits the toolUse block
// (verified live on Converse, us.anthropic.claude-haiku-5-5, us-west-2,
// 2026-10-08). Mirrors FORCED_TOOL_CHOICE_UNSUPPORTED in idp_common/bedrock/client.py.
const modelCanBeForced = (modelId: unknown): boolean => {
  if (typeof modelId !== 'string' || !modelId) {
    // Unknown model: assume the common case rather than hiding a tab the user
    // configured. The backend is what decides; this only affects the preview.
    return true;
  }
  const id = modelId.toLowerCase();
  if (id === 'lambdahook') return false;
  if (id.includes('openai.gpt-5')) return false;
  if (id.includes('claude-opus-5-5')) return false;
  if (id.includes('claude-sonnet-5-5')) return false;
  // Sonnet 5.6 and Opus 5.6 reject forcing too (verified live on Converse, us.
  // profiles, us-east-1, 2026-12-21; their model cards allow tool_choice auto and
  // none only), and the same substring reasoning applies to them.
  if (id.includes('claude-opus-5-6')) return false;
  if (id.includes('claude-sonnet-5-6')) return false;
  return true;
};

// Whether Bedrock structured outputs reaches this model. Mirrors
// STRUCTURED_OUTPUT_BASE_NAMES in idp_common/bedrock/client.py (the Claude models
// whose Bedrock model card lists the capability); a test there reads this list
// back and fails if the two differ. Matched as a prefix of the base name, like the
// backend, so dated foundation ids resolve.
export const STRUCTURED_OUTPUT_MODEL_STEMS = [
  'claude-haiku-4-5',
  'claude-haiku-5-5',
  'claude-sonnet-4-5',
  'claude-sonnet-4-6',
  'claude-sonnet-5',
  'claude-sonnet-5-5',
  'claude-opus-4-5',
  'claude-opus-4-6',
  'claude-opus-4-7',
  'claude-opus-4-8',
  'claude-opus-5',
  'claude-opus-5-5',
  'claude-sonnet-5-6',
  'claude-opus-5-6',
];

export const modelTakesStructuredOutput = (modelId: unknown): boolean => {
  if (typeof modelId !== 'string' || !modelId) return false;
  const id = modelId.toLowerCase();
  const at = id.indexOf('anthropic.');
  if (at < 0) return false;
  const base = id.slice(at + 'anthropic.'.length);
  return STRUCTURED_OUTPUT_MODEL_STEMS.some((stem) => base.startsWith(stem));
};

/**
 * Whether structured outputs applies to this step's request: the Extraction step in
 * Simple mode, `extraction.structured_output.enabled` on, and a class model that takes
 * it. The request then carries the class schema as its output format, which the
 * preview neither displays nor counts, so the stats row says so. The backend can
 * still fall back for a schema beyond the limits, which the preview does not check.
 */
export const structuredOutputApplies = (
  formValues: Record<string, unknown> | null | undefined,
  selectedClass: Record<string, unknown> | null | undefined,
  selectedStep: string,
): boolean => {
  const extraction = (formValues?.extraction as Record<string, unknown>) || {};
  const structuredOutput = (extraction.structured_output as Record<string, unknown>) || {};
  return (
    selectedStep === 'extraction' &&
    extractionModeOf(formValues) === 'simple' &&
    boolish(structuredOutput.enabled, false) &&
    modelTakesStructuredOutput(extractionModelFor(formValues, selectedClass).model)
  );
};

export const schemaDivergenceFor = (
  formValues: Record<string, unknown> | null | undefined,
  selectedClass: Record<string, unknown> | null | undefined,
  selectedStep: string,
): { wrapped: boolean; probe: boolean; forcedTool: boolean; restatesSchema: boolean } => {
  const extraction = (formValues?.extraction as Record<string, unknown>) || {};
  const detection = (extraction.multi_instance_detection as Record<string, unknown>) || {};
  const forcedTool = (extraction.forced_tool as Record<string, unknown>) || {};
  const agentic = (extraction.agentic as Record<string, unknown>) || {};
  const mode = extractionModeOf(formValues);
  const isExtraction = selectedStep === 'extraction';
  const classModel = extractionModelFor(formValues, selectedClass).model;
  // Where structured outputs applies it replaces the forced tool, so no toolConfig
  // is sent and there is no Tool Schema tab to show.
  const structuredInstead = structuredOutputApplies(formValues, selectedClass, selectedStep);
  return {
    wrapped: Boolean(selectedClass?.[X_AWS_IDP_MULTI_INSTANCE]),
    probe: boolish(detection.enabled, false) && isExtraction,
    // The forced-tool gate is fed the model this class actually calls, so a class
    // whose own model rejects forcing gets no Tool Schema tab (and the reverse).
    forcedTool:
      boolish(forcedTool.enabled, false) && !structuredInstead && mode === 'simple' && isExtraction && modelCanBeForced(classModel),
    restatesSchema: boolish(agentic.restate_schema_in_system_prompt, true) && mode === 'advanced' && isExtraction,
  };
};

export function getAttributeNamesForClass(cls: ClassSchema): string[] {
  const properties = cls.properties;
  if (!properties || typeof properties !== 'object') return [];

  const names: string[] = [];
  const seen = new Set<string>();

  const walk = (props: Record<string, PropertySchema>, parentPath = '', activeRefs: ReadonlySet<string> = new Set()): void => {
    for (const [propName, rawSchema] of Object.entries(props)) {
      if (names.length >= MAX_WALK_NAMES) return;
      if (!rawSchema || typeof rawSchema !== 'object') continue;
      const fullPath = parentPath ? `${parentPath}.${propName}` : propName;

      const emit = (): void => {
        if (!seen.has(fullPath)) {
          seen.add(fullPath);
          names.push(fullPath);
        }
      };

      const ref = rawSchema[REF_FIELD];
      if (typeof ref === 'string' && activeRefs.has(ref)) {
        emit();
        continue;
      }
      const branchRefs = typeof ref === 'string' ? new Set([...activeRefs, ref]) : activeRefs;

      const propSchema = derefSchema(rawSchema, cls);
      const propType = propSchema.type;

      if (propType === 'object') {
        const nested = propSchema.properties;
        if (nested && typeof nested === 'object' && Object.keys(nested).length > 0) {
          walk(nested, fullPath, branchRefs);
          continue;
        }
        // Object with no declared properties — emit the parent name itself.
      } else if (propType === 'array') {
        // ``items`` may legally be a LIST (draft-07 tuple form), so only a
        // plain object is safe to read keys off.
        const itemsRaw =
          propSchema.items && typeof propSchema.items === 'object' && !Array.isArray(propSchema.items) ? propSchema.items : {};
        const itemsRef = itemsRaw[REF_FIELD];
        if (!(typeof itemsRef === 'string' && branchRefs.has(itemsRef))) {
          const itemsSchema = derefSchema(itemsRaw, cls);
          if (itemsSchema.type === 'object') {
            const nested = itemsSchema.properties;
            if (nested && typeof nested === 'object' && Object.keys(nested).length > 0) {
              const itemRefs = typeof itemsRef === 'string' ? new Set([...branchRefs, itemsRef]) : branchRefs;
              walk(nested, fullPath, itemRefs);
              continue;
            }
          }
        }
        // Scalar array (or array with no item properties) — emit the parent.
      }

      emit();
    }
  };

  walk(properties);
  return names;
}

/**
 * Format the optional ``{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}``
 * placeholder as an XML-tagged listing for page-level classification
 * prompts. Mirrors
 * ``ClassificationService._format_classes_and_attributes_list()`` in the
 * Python backend, including the soft cap and ``...(+N more)`` truncation
 * marker for classes with > MAX_ATTRIBUTES_PER_CLASS schema attributes.
 */
function formatClassAndAttributeNamesAndDescriptions(classes: ClassSchema[]): string {
  return classes
    .map((cls) => {
      const className = getClassId(cls);
      const description = cls.description || '';
      const attrNames = getAttributeNamesForClass(cls);
      let attrsText: string;
      if (attrNames.length === 0) {
        attrsText = noSchemaAttributes;
      } else if (attrNames.length > MAX_ATTRIBUTES_PER_CLASS) {
        const overflow = attrNames.length - MAX_ATTRIBUTES_PER_CLASS;
        attrsText = attrNames.slice(0, MAX_ATTRIBUTES_PER_CLASS).join(', ') + attributesOverflowOpen + overflow + attributesOverflowClose;
      } else {
        attrsText = attrNames.join(', ');
      }
      return classBlockOpen + className + classBlockDescription + description + classBlockAttributes + attrsText + classBlockClose;
    })
    .join('\n');
}

/**
 * Format a class schema as cleaned JSON for extraction/assessment prompts.
 * Mirrors the Python _format_schema_for_prompt() logic in extraction/service.py.
 */
function formatSchemaForPrompt(schema: ClassSchema): string {
  const cleaned = cleanSchemaForPrompt(schema as Record<string, unknown>);
  return JSON.stringify(cleaned, null, 2);
}

/**
 * The ``toolSpec`` a forced extraction request carries.
 *
 * All three members are billed input, which is the whole reason this is previewed
 * as one object rather than as a bare schema.
 */
function toolSpecFor(schema: ClassSchema): Record<string, unknown> {
  return {
    name: EXTRACTION_TOOL_NAME,
    description: extractionToolDescription,
    inputSchema: { json: toolInputSchemaFor(schema) },
  };
}

/** The toolSpec pretty-printed, for reading and copying. */
export function formatToolSpecForPreview(schema: ClassSchema): string {
  return JSON.stringify(toolSpecFor(schema), null, 2);
}

/**
 * The toolSpec as it is actually serialized onto the request — compact.
 *
 * Used for the token estimate while the pretty form is displayed, because the
 * indentation is a display choice of this component, not something the model is
 * billed for. On the lending ``Payslip`` class the difference is ~1,250 vs
 * ~1,780 estimated tokens, so counting the pretty form would overstate the cost
 * of Schema Enforcement by ~40% — the opposite of the reason this tab exists.
 * (Contrast the prose schema in the task prompt, which the backend really does
 * indent with ``json.dumps(indent=2)``.)
 */
export function toolSpecWireText(schema: ClassSchema): string {
  return JSON.stringify(toolSpecFor(schema));
}

/**
 * The ``Expected Schema:`` block the agentic path appends to the SYSTEM prompt
 * when ``agentic.restate_schema_in_system_prompt`` is on (the default).
 *
 * Mirrors ``agentic_idp._build_system_prompt``'s concatenation, but the JSON is an
 * APPROXIMATION and the UI says so. The backend restates
 * ``model_json_schema()`` of a Pydantic model generated from the class
 * (``create_pydantic_model_from_json_schema``), and that generated schema is a
 * different document from the class schema in both directions:
 *
 * - larger, dominantly: every field gains a ``title``; every optional field
 *   becomes ``anyOf: [<type>, {"type": "null"}]`` with ``default: null``; every
 *   REQUIRED SCALAR also becomes ``anyOf: [<type>, {"type": "null"}]`` (no
 *   default — the backend's transport model lets the agent abstain on a cell it
 *   cannot read, #782, while ``required`` itself is kept); and groups become
 *   ``$defs`` entries with their own titles;
 * - smaller, marginally: object-level ``description`` is dropped (the class
 *   description on every shipped preset, plus ``$defs`` group descriptions).
 *
 * Net, on the shipped lending presets, the real block is ~1.7x (Payslip) to ~2.9x
 * (W2) the size of what the browser can render. So this UNDER-states the real
 * restatement — which is still far better than the previous behaviour of omitting
 * it entirely, but it must not be presented as exact. Reproducing the generator
 * in TypeScript is not worth a second implementation of a Pydantic code
 * generator; saying what it does is.
 */
export function expectedSchemaBlockFor(schema: ClassSchema): string {
  return expectedSchemaLabel + NEWLINE + formatSchemaForPrompt(schema);
}

/**
 * Estimate token count from text (rough approximation: ~4 chars per token for English).
 */
function estimateTokens(text: string): number {
  if (!text) return 0;
  return Math.ceil(text.length / 4);
}

/** Delimiters used to mark config-substituted values for highlighting */
const CONFIG_START = '\u00AB'; // «
const CONFIG_END = '\u00BB'; // »

/**
 * Fill config-derived placeholders in a prompt template and mark document-specific ones.
 *
 * Config-derived placeholders (filled with actual values and wrapped in « » markers):
 *   - {CLASS_NAMES_AND_DESCRIPTIONS} → formatted class list
 *   - {ATTRIBUTE_NAMES_AND_DESCRIPTIONS} → cleaned JSON schema
 *   - {DOCUMENT_CLASS} → selected class name
 *
 * Document-specific placeholders (replaced with descriptive markers):
 *   - {DOCUMENT_TEXT}, {DOCUMENT_IMAGE}, {EXTRACTION_RESULTS}, etc.
 *
 * Also strips <<CACHEPOINT>> markers for clean display.
 */
function renderPrompt(template: string, configSubstitutions: Record<string, string>, placeholderLabels: Record<string, string>): string {
  if (!template) return '';

  let result = template;

  // Fill config-derived placeholders, wrapping substituted values in markers for highlighting
  for (const [key, value] of Object.entries(configSubstitutions)) {
    // A function replacement: a value holding `$&` or `$1` (a schema, a translated
    // marker) must be inserted as written, not read as a replacement pattern.
    result = result.replace(new RegExp(`\\{${key}\\}`, 'g'), () => `${CONFIG_START}${value}${CONFIG_END}`);
  }

  // Replace document-specific placeholders with descriptive markers
  for (const [placeholder, label] of Object.entries(placeholderLabels)) {
    result = result.replace(new RegExp(`\\{${placeholder}\\}`, 'g'), () => label);
  }

  // Strip <<CACHEPOINT>> markers
  result = result.replace(/<<CACHEPOINT>>/g, '');

  // Clean up excessive blank lines
  result = result.replace(/\n{3,}/g, '\n\n');

  return result.trim();
}

// ─── Styles ──────────────────────────────────────────────────────────────────

const PROMPT_PREVIEW_STYLES = `
  .prompt-preview-content {
    font-family: 'Monaco', 'Menlo', 'Ubuntu Mono', 'Consolas', monospace;
    font-size: 13px;
    line-height: 1.6;
    white-space: pre-wrap;
    word-wrap: break-word;
    background-color: ${colorBackgroundCellShaded};
    border: 1px solid ${colorBorderDividerDefault};
    border-radius: 8px;
    padding: 16px;
    min-height: 200px;
    height: 50vh;
    overflow-y: auto;
    overflow-x: auto;
    color: ${colorTextBodyDefault};
    resize: vertical;
  }

  .prompt-preview-content .runtime-placeholder {
    background-color: ${colorBackgroundStatusWarning};
    border: 1px solid ${colorBorderStatusWarning};
    border-radius: 4px;
    padding: 2px 6px;
    font-style: italic;
    color: ${colorTextStatusWarning};
    display: inline;
  }

  .prompt-preview-content .config-value {
    background-color: ${colorBackgroundStatusSuccess};
    border: 1px solid ${colorBorderStatusSuccess};
    border-radius: 4px;
    padding: 2px 6px;
    color: ${colorTextStatusSuccess};
  }

  .prompt-stats-row {
    display: flex;
    gap: 16px;
    align-items: center;
    flex-wrap: wrap;
  }

  .prompt-stat-item {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: ${colorTextBodySecondary};
  }
`;

// ─── Sub-components ──────────────────────────────────────────────────────────

/**
 * Renders a prompt template with syntax highlighting for placeholders.
 * Config-derived values are shown in green, runtime placeholders in yellow.
 */
const HighlightedPrompt = ({ text }: { text: string }): React.JSX.Element => {
  if (!text) {
    return (
      <Box color="text-body-secondary">
        <span style={{ fontStyle: 'italic' }}>
          <FormattedMessage {...messages.noPromptTemplate} />
        </span>
      </Box>
    );
  }

  // Parse text into segments: plain text, runtime placeholders (yellow), and config values (green)
  // Config values are wrapped in « » markers by renderPrompt()
  // Runtime placeholders start with emoji prefixes (📄, 🖼️, etc.)
  const segments: React.ReactNode[] = [];
  let keyCounter = 0;

  // Combined regex: match either config-value markers «...» or runtime placeholder markers
  const combinedRegex = /(\u00AB[\s\S]*?\u00BB)|((?:📄|🖼️|📊|🔍|✅|📝|📚)\s*\[.*?\])/gu;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = combinedRegex.exec(text)) !== null) {
    // Add plain text before this match
    if (match.index > lastIndex) {
      segments.push(text.substring(lastIndex, match.index));
    }

    if (match[1]) {
      // Config-substituted value (green) — strip the « » delimiters
      const configContent = match[1].substring(1, match[1].length - 1);
      segments.push(
        <span key={`cv-${keyCounter++}`} className="config-value">
          {configContent}
        </span>,
      );
    } else if (match[2]) {
      // Runtime placeholder (yellow)
      segments.push(
        <span key={`ph-${keyCounter++}`} className="runtime-placeholder">
          {match[2]}
        </span>,
      );
    }

    lastIndex = match.index + match[0].length;
  }

  // Add any remaining plain text after the last match
  if (lastIndex < text.length) {
    segments.push(text.substring(lastIndex));
  }

  return <div className="prompt-preview-content">{segments}</div>;
};

/**
 * Stats bar showing token estimates and model info.
 *
 * The total must cover everything config puts on the wire, not just the prose
 * prompts: a user who turns Schema Enforcement on and sees the total move by 0
 * has been told, by the one number they came here to read, that forcing is free.
 * `toolSpec` is the empty string when no forced tool is sent, so the stat and its
 * contribution to the total disappear together.
 */
const PromptStats = ({
  systemPrompt,
  taskPrompt,
  toolSpec,
  model,
  modelFromClass,
  builtInSystem,
  outputSchema,
}: {
  systemPrompt: string;
  taskPrompt: string;
  toolSpec: string;
  model: string;
  /** The model is the selected class's own `x-aws-idp-extraction-model`. */
  modelFromClass: boolean;
  /**
   * The agent's built-in system prompt is sent (Advanced extraction): `systemPrompt`
   * then holds only the restated schema appended to it, and the built-in prompt itself
   * is in neither the stats nor the total.
   */
  builtInSystem: boolean;
  /** Structured outputs applies, so the request carries the class schema as its output format, uncounted here. */
  outputSchema: boolean;
}): React.JSX.Element => {
  const intl = useIntl();
  const systemTokens = estimateTokens(systemPrompt);
  const taskTokens = estimateTokens(taskPrompt);
  const toolTokens = estimateTokens(toolSpec);
  const totalTokens = systemTokens + taskTokens + toolTokens;
  const tokens = (count: number): string => intl.formatMessage(messages.statTokens, { count });
  let covers = toolTokens > 0 ? messages.statsCoversTool : messages.statsCovers;
  if (outputSchema) covers = messages.statsCoversStructuredOutput;
  if (builtInSystem) covers = systemTokens > 0 ? messages.statsCoversAdvancedRestated : messages.statsCoversAdvanced;

  return (
    <div className="prompt-stats-row">
      <div className="prompt-stat-item">
        <Badge color="blue">{intl.formatMessage(messages.statModel)}</Badge>
        <span>{model || intl.formatMessage(messages.statModelNotConfigured)}</span>
        {model && modelFromClass && (
          <span>
            <FormattedMessage {...messages.statModelFromClass} values={{ key: X_AWS_IDP_EXTRACTION_MODEL, code }} />
          </span>
        )}
      </div>
      {(!builtInSystem || systemTokens > 0) && (
        <div className="prompt-stat-item">
          <Badge color="grey">{intl.formatMessage(builtInSystem ? messages.statRestatedSchema : messages.statSystem)}</Badge>
          <span>{tokens(systemTokens)}</span>
        </div>
      )}
      <div className="prompt-stat-item">
        <Badge color="grey">{intl.formatMessage(messages.statTask)}</Badge>
        <span>{tokens(taskTokens)}</span>
      </div>
      {toolTokens > 0 && (
        <div className="prompt-stat-item">
          <Badge color="grey">{intl.formatMessage(messages.statToolSchema)}</Badge>
          <span>{tokens(toolTokens)}</span>
        </div>
      )}
      <div className="prompt-stat-item">
        <Badge color="green">{intl.formatMessage(messages.statTotal)}</Badge>
        <span>{tokens(totalTokens)}</span>
      </div>
      <div className="prompt-stat-item" style={{ marginLeft: 'auto', fontSize: '12px', color: colorTextBodySecondary }}>
        {intl.formatMessage(covers)}
      </div>
    </div>
  );
};

// ─── Main Component ──────────────────────────────────────────────────────────

const PromptPreview = ({ formValues }: PromptPreviewProps): React.JSX.Element => {
  const intl = useIntl();
  const [selectedStep, setSelectedStep] = useState<StepName>('classification');
  const [selectedClassId, setSelectedClassId] = useState<string | null>(null);

  // Extract classes from config
  const classes = useMemo((): ClassSchema[] => {
    const raw = formValues?.classes;
    if (!Array.isArray(raw)) return [];
    return raw as ClassSchema[];
  }, [formValues?.classes]);

  // Build class options for the dropdown
  const classOptions = useMemo(
    () =>
      classes.map((cls) => ({
        value: getClassId(cls),
        label: `${getClassId(cls)}${cls.description ? ` — ${cls.description.substring(0, 60)}` : ''}`,
      })),
    [classes],
  );

  // Auto-select first class when classes change or class selection is cleared
  React.useEffect(() => {
    if (classes.length > 0 && !selectedClassId) {
      setSelectedClassId(getClassId(classes[0]));
    } else if (classes.length === 0) {
      setSelectedClassId(null);
    }
  }, [classes, selectedClassId]);

  const selectedClass = useMemo((): ClassSchema | null => {
    if (!selectedClassId) return null;
    return classes.find((cls) => getClassId(cls) === selectedClassId) || null;
  }, [classes, selectedClassId]);

  // Which steps the CURRENT configuration actually runs. The split-then-classify
  // halves exist only under `strategy: split_then_classify`, and the combined call
  // only when it is not. Offering an unreachable step would render an empty prompt,
  // which reads as a broken preview rather than as an inapplicable option.
  const availableSteps = useMemo(() => {
    const cls = (formValues?.classification as Record<string, unknown>) || {};
    const splitThenClassify = String(cls.strategy ?? 'combined') === 'split_then_classify';
    return STEPS.filter((step) => {
      if (step.value === 'classification') return !splitThenClassify;
      if (step.value === 'classification_splitting' || step.value === 'classification_section') {
        return splitThenClassify;
      }
      return true;
    }).map((step) => ({ value: step.value as string, label: intl.formatMessage(step.label) }));
  }, [formValues, intl]);

  // Switching strategy must not leave the picker on a step that no longer
  // exists: the prompt pane would go blank with nothing saying why.
  useEffect(() => {
    if (!availableSteps.some((step) => step.value === selectedStep)) {
      setSelectedStep((availableSteps[0]?.value as StepName) ?? 'extraction');
    }
  }, [availableSteps, selectedStep]);

  // Get the step config (system_prompt, task_prompt, model). For the v0.6
  // 'extraction' and 'confidence' views this composes the actual template that
  // will run given confidence.mode + geometry.mode (mirrors the Python
  // prompt_assembly selectors), so the preview reflects real behavior.
  // The step's prompts, built from either the values as typed (the Raw tabs show
  // exactly that, comments included) or the values as sent: {# ... #} comments
  // are removed before any request (idp_common/prompt_comments.py), so the
  // rendered tabs and the token counts use the stripped values.
  const sentConfig = useMemo(() => stripPromptCommentsInConfig(formValues || {}) as Record<string, unknown>, [formValues]);
  const classPrompts = useMemo(() => {
    const sentClasses = Array.isArray(sentConfig.classes) ? (sentConfig.classes as ClassSchema[]) : [];
    const sentClass = selectedClassId ? sentClasses.find((cls) => getClassId(cls) === selectedClassId) : undefined;
    const prompts = classExtractionPromptsFor(sentConfig, sentClass);
    return {
      ...prompts,
      // Decided on the stripped class too: a comment-only class task prompt is
      // empty on the backend, so it is not the downgrade's opt-out there either.
      downgraded: simpleIntegratedDowngraded(sentConfig, sentClass),
      confidenceFallback: classPromptConfidenceFallback(sentConfig, prompts.task),
    };
  }, [sentConfig, selectedClassId]);
  const stepConfigFor = useCallback(
    (sent: Record<string, unknown>): StepConfig => {
      const extraction = (sent.extraction as Record<string, unknown>) || {};
      const confidence = (extraction.confidence as Record<string, unknown>) || {};
      const geometry = (extraction.geometry as Record<string, unknown>) || {};
      const mode = String(confidence.mode ?? 'separate');
      const geomMode = String(geometry.mode ?? 'ocr_only');
      const needsBbox = LLM_BOX_GEOMETRY_MODES.includes(geomMode);
      // v0.6: bbox block lives under geometry; confidence prompt under confidence.
      const bboxBlock = String(geometry.task_prompt_bbox ?? '');

      if (selectedStep === 'extraction') {
        // The class's own prompts win, decided on the comment-stripped class (see
        // classExtractionPromptsFor) and read from `sent`, so the Raw tabs show the
        // class prompt as typed and the rendered tabs show it as sent.
        const sentClasses = Array.isArray(sent.classes) ? (sent.classes as ClassSchema[]) : [];
        const sentClass = sentClasses.find((cls) => getClassId(cls) === selectedClassId);
        const system = classPrompts.system
          ? String(sentClass?.[X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT] ?? '')
          : String(extraction.system_prompt ?? '');
        if (classPrompts.task) {
          // Replaces the configured prompt wholesale, integrated-confidence
          // variants included, and gets no bounding-box block — exactly as
          // _build_extraction_content and _agentic_task_prompt send it.
          return {
            system_prompt: system,
            task_prompt: String(sentClass?.[X_AWS_IDP_EXTRACTION_TASK_PROMPT] ?? ''),
            model: extractionModelFor(sent, sentClass).model,
          };
        }
        // A Simple + integrated section on a list-bearing class is downgraded to a
        // separate pass server-side and gets the PLAIN prompt; show that.
        const integrated = mode === 'integrated' && !classPrompts.downgraded;
        let task = String(extraction.task_prompt ?? '');
        if (integrated) {
          // Mirrors prompt_assembly.select_extraction_task_prompt: Simple mode uses
          // the 1S-TopK template, Advanced the tool-based one. The two differ, so
          // picking by mode is load-bearing rather than cosmetic.
          const topk = String(extraction.task_prompt_extraction_with_confidence_topk ?? '');
          const tool = String(extraction.task_prompt_extraction_with_confidence ?? '');
          task = (extractionModeOf(formValues) === 'simple' ? topk : tool) || String(extraction.task_prompt ?? '');
          if (needsBbox) task = appendBboxBlock(task, bboxBlock);
        }
        return {
          system_prompt: system,
          task_prompt: task,
          model: extractionModelFor(sent, sentClass).model,
        };
      }

      if (selectedStep === 'confidence') {
        let task = String(confidence.task_prompt ?? '');
        if (needsBbox) task = appendBboxBlock(task, bboxBlock);
        return {
          system_prompt: String(confidence.system_prompt ?? ''),
          task_prompt: task,
          model: String(confidence.model ?? ''),
        };
      }

      if (CLASSIFICATION_STEPS.includes(selectedStep)) {
        return resolveClassificationStepPrompt(
          (sent.classification as Record<string, unknown>) || {},
          selectedStep as ClassificationStep,
          classes.length,
        );
      }

      const cfg = sent[selectedStep];
      if (!cfg || typeof cfg !== 'object') return {};
      return cfg as StepConfig;
    },
    [formValues, selectedStep, selectedClassId, classPrompts, classes],
  );
  const stepConfig = useMemo(() => stepConfigFor(sentConfig), [stepConfigFor, sentConfig]);
  const rawStepConfig = useMemo(() => stepConfigFor(formValues || {}), [stepConfigFor, formValues]);

  // Whether this step needs a class selection
  const needsClassSelection = selectedStep === 'extraction' || selectedStep === 'confidence';

  // Get selected class schema

  const schemaDivergence = useMemo(
    () => schemaDivergenceFor(formValues, selectedClass, selectedStep),
    [formValues, selectedClass, selectedStep],
  );

  // The runtime markers, in the current language. Only the marker text is
  // translated; the icon and brackets are what HighlightedPrompt matches.
  const placeholderLabels = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(DOCUMENT_PLACEHOLDER_MARKERS).map(([key, { icon, message }]) => [key, `${icon} [${intl.formatMessage(message)}]`]),
      ),
    [intl],
  );

  // Advanced extraction sends the agent's built-in system prompt, which the preview
  // does not display (see usesBuiltInSystemPrompt).
  const builtInSystem = usesBuiltInSystemPrompt(formValues, selectedStep);
  const outputSchema = structuredOutputApplies(formValues, selectedClass, selectedStep);

  // The class's own extraction model, when it sets one (Extraction step only; see
  // extractionModelFor). stepConfig.model already holds the resolved model.
  const modelFromClass = selectedStep === 'extraction' && extractionModelFor(formValues, selectedClass).fromClass;

  // Build config-derived substitutions based on the selected step
  const buildSubstitutions = useCallback((): Record<string, string> => {
    const subs: Record<string, string> = {};
    const noClass = `[${intl.formatMessage(messages.noClassSelected)}]`;

    switch (selectedStep) {
      case 'classification':
      case 'classification_section':
        subs.CLASS_NAMES_AND_DESCRIPTIONS = formatClassNamesAndDescriptions(classes);
        // Optional opt-in placeholder. Only materialized into the rendered
        // prompt if the template references it; substitutions for
        // unreferenced keys are no-ops.
        subs.CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS = formatClassAndAttributeNamesAndDescriptions(classes);
        // {BOUNDARY_HINTS} belongs to the splitting step alone — the block
        // it renders tells the model to report no document type, which is the
        // one thing these two steps exist to do — so the service substitutes
        // empty here. It has no DOCUMENT_PLACEHOLDER_MARKERS entry either, so
        // without this the literal token would survive into the preview while
        // the real call drops it.
        subs.BOUNDARY_HINTS = '';
        break;

      case 'classification_splitting': {
        // ⚠️ The splitting call gets NO class vocabulary — that absence is the
        // prefix saving split-then-classify exists for, so rendering the listing
        // here would show a prompt costing what a combined call costs. {BOUNDARY_HINTS} carries the
        // class NAMES only, and only when boundary_hints asks for them.
        const cls = (formValues?.classification as Record<string, unknown>) || {};
        const hints = String(objAt(cls, 'split_then_classify', 'splitting', 'llm').boundary_hints ?? 'none');
        subs.CLASS_NAMES_AND_DESCRIPTIONS = '';
        subs.CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS = '';
        // Splitting sends no examples either, for the same reason and at a
        // larger saving — an example is a page shown with its class, and it
        // carries images. Set explicitly so the generic
        // DOCUMENT_PLACEHOLDER_MARKERS marker ("will be inserted here at
        // runtime") does not promise content this stage never sends.
        subs.FEW_SHOT_EXAMPLES = '';
        subs.BOUNDARY_HINTS =
          hints === 'class_names' && classes.length
            ? `<document-type-hints>\n${classes.map((c) => getClassId(c)).join(', ')}\n</document-type-hints>`
            : '';
        break;
      }

      case 'extraction':
        if (selectedClass) {
          subs.DOCUMENT_CLASS = getClassId(selectedClass);
          subs.ATTRIBUTE_NAMES_AND_DESCRIPTIONS = formatSchemaForPrompt(selectedClass);
        } else {
          subs.DOCUMENT_CLASS = noClass;
          subs.ATTRIBUTE_NAMES_AND_DESCRIPTIONS = noClass;
        }
        break;

      case 'confidence':
        if (selectedClass) {
          subs.DOCUMENT_CLASS = getClassId(selectedClass);
          subs.ATTRIBUTE_NAMES_AND_DESCRIPTIONS = formatSchemaForPrompt(selectedClass);
        } else {
          subs.DOCUMENT_CLASS = noClass;
          subs.ATTRIBUTE_NAMES_AND_DESCRIPTIONS = noClass;
        }
        break;

      case 'summarization':
        // Summarization only has document-specific placeholders
        break;
    }

    return subs;
  }, [selectedStep, classes, selectedClass, intl]);

  // Render the prompts. In Advanced mode the agent is sent its BUILT-IN system
  // prompt, not extraction.system_prompt, so the rendered System tab holds none of
  // the configured text and the token total does not count it. What the agentic path
  // appends to that built-in prompt — the class schema, when restatement is on — is
  // shown and counted: without it the total under-reports the real prompt, and
  // toggling the one knob whose entire purpose is token count moves nothing. It is wrapped in the config-value markers, so it renders as
  // a config-derived block rather than as authored template text — and the Raw
  // System Template tab still shows only what the user typed.
  const { renderedSystemPrompt, renderedTaskPrompt, rawSystemPrompt, rawTaskPrompt } = useMemo(() => {
    const subs = buildSubstitutions();
    const sysTemplate = stepConfig.system_prompt || '';
    const taskTemplate = stepConfig.task_prompt || '';
    let renderedSystem = builtInSystem ? '' : renderPrompt(sysTemplate, subs, placeholderLabels);
    if (schemaDivergence.restatesSchema && selectedClass) {
      const block = `${CONFIG_START}${expectedSchemaBlockFor(selectedClass)}${CONFIG_END}`;
      renderedSystem = renderedSystem ? renderedSystem + BLANK_LINE + block : block;
    }

    return {
      renderedSystemPrompt: renderedSystem,
      renderedTaskPrompt: renderPrompt(taskTemplate, subs, placeholderLabels),
      rawSystemPrompt: rawStepConfig.system_prompt || '',
      rawTaskPrompt: rawStepConfig.task_prompt || '',
    };
  }, [stepConfig, rawStepConfig, buildSubstitutions, schemaDivergence.restatesSchema, selectedClass, builtInSystem, placeholderLabels]);

  // The forced toolSpec, when one is actually sent. Empty otherwise, which is what
  // keeps it out of both the tab list and the token total. Two forms: the pretty
  // one is displayed and copied, the compact one is what the tokens are counted
  // from — see toolSpecWireText.
  const toolSpecText = useMemo(
    () => (schemaDivergence.forcedTool && selectedClass ? formatToolSpecForPreview(selectedClass) : ''),
    [schemaDivergence.forcedTool, selectedClass],
  );

  const toolSpecWire = useMemo(
    () => (schemaDivergence.forcedTool && selectedClass ? toolSpecWireText(selectedClass) : ''),
    [schemaDivergence.forcedTool, selectedClass],
  );

  // Counted off the CLEANED schema, so an `x-aws-idp-*` extension carrying its own
  // nested payload can never contribute a phantom "renamed" name.
  const renamedToolProperties = useMemo(
    () => (schemaDivergence.forcedTool && selectedClass ? invalidToolPropertyNames(toolInputSchemaFor(selectedClass)) : []),
    [schemaDivergence.forcedTool, selectedClass],
  );

  // The copy button's failure text is the same on every tab.
  const copyFailed = intl.formatMessage(messages.copyFailed);

  return (
    <SpaceBetween size="m">
      <style>{PROMPT_PREVIEW_STYLES}</style>

      {/* Controls row */}
      <Container>
        <ColumnLayout columns={needsClassSelection ? 2 : 1}>
          <FormField label={intl.formatMessage(messages.stepLabel)} description={intl.formatMessage(messages.stepDescription)}>
            <Select
              selectedOption={availableSteps.find((s) => s.value === selectedStep) || null}
              onChange={({ detail }) => setSelectedStep(detail.selectedOption.value as StepName)}
              options={availableSteps}
            />
          </FormField>

          {needsClassSelection && (
            <FormField label={intl.formatMessage(messages.classLabel)} description={intl.formatMessage(messages.classDescription)}>
              <Select
                selectedOption={classOptions.find((o) => o.value === selectedClassId) || null}
                onChange={({ detail }) => setSelectedClassId(detail.selectedOption.value ?? null)}
                options={classOptions}
                placeholder={intl.formatMessage(messages.classPlaceholder)}
                empty={intl.formatMessage(messages.classEmpty)}
              />
            </FormField>
          )}
        </ColumnLayout>
      </Container>

      {/* Settings-aware note: which composed prompt is shown for this step */}
      {(selectedStep === 'extraction' || selectedStep === 'confidence') &&
        (() => {
          const extraction = (formValues?.extraction as Record<string, unknown>) || {};
          const confidence = (extraction.confidence as Record<string, unknown>) || {};
          const geometry = (extraction.geometry as Record<string, unknown>) || {};
          const mode = String(confidence.mode ?? 'separate'); // off | separate | integrated
          const enabled = mode !== 'off';
          const geomMode = String(geometry.mode ?? 'ocr_only');
          const bbox = intl.formatMessage(LLM_BOX_GEOMETRY_MODES.includes(geomMode) ? messages.bboxAppended : messages.bboxNone, {
            geometry: geomMode,
          });
          let msg: string;
          if (selectedStep === 'extraction') {
            const classNotes = [
              classPrompts.task && (
                <span key="task">
                  <FormattedMessage {...messages.classTaskPrompt} values={{ key: X_AWS_IDP_EXTRACTION_TASK_PROMPT, code }} />
                </span>
              ),
              classPrompts.task && mode === 'integrated' && (
                <span key="integrated">
                  <FormattedMessage {...messages.classTaskPromptIntegrated} />
                </span>
              ),
              classPrompts.confidenceFallback === 'simple' && (
                <span key="confidence-fallback-simple">
                  <FormattedMessage {...messages.classTaskPromptConfidenceFallbackSimple} values={{ g1: 'G1', p1: 'P1', code }} />
                </span>
              ),
              classPrompts.confidenceFallback === 'advanced' && (
                <span key="confidence-fallback">
                  <FormattedMessage
                    {...messages.classTaskPromptConfidenceFallback}
                    values={{ block: '<confidence-assessment>', setting: 'extraction.task_prompt_extraction_with_confidence', code }}
                  />
                </span>
              ),
              classPrompts.task && mode === 'integrated' && LLM_BOX_GEOMETRY_MODES.includes(geomMode) && (
                <span key="no-boxes">
                  <FormattedMessage
                    {...messages.classTaskPromptNoBoxes}
                    values={{ geometry: geomMode, setting: 'extraction.geometry.task_prompt_bbox', code }}
                  />
                </span>
              ),
              classPrompts.system && (
                <span key="system">
                  <FormattedMessage
                    {...messages.classSystemPrompt}
                    values={{ key: X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT, setting: 'extraction.system_prompt', code }}
                  />
                </span>
              ),
              classPrompts.systemUnused && (
                <span key="system-unused">
                  <FormattedMessage
                    {...messages.classSystemPromptUnused}
                    values={{ key: X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT, setting: 'extraction.system_prompt', code }}
                  />
                </span>
              ),
            ].filter(Boolean);
            if (classPrompts.task) {
              // The configured-prompt note below would describe a template this
              // class does not send, so the class notes replace it.
              return (
                <Alert type="info">
                  <SpaceBetween size="xxs">{classNotes}</SpaceBetween>
                </Alert>
              );
            }
            const downgraded = classPrompts.downgraded;
            msg = downgraded
              ? intl.formatMessage(messages.extractionDowngraded, {
                  setting: 'extraction.task_prompt',
                  snippet: `${X_AWS_IDP_ALLOW_INTEGRATED_LISTS}: true`,
                })
              : mode === 'integrated'
                ? `${intl.formatMessage(messages.extractionIntegrated)} ${bbox}`
                : intl.formatMessage(messages.extractionOnly);
            if (classNotes.length) {
              return (
                <Alert type="info">
                  <SpaceBetween size="xxs">
                    <span>{msg}</span>
                    {classNotes}
                  </SpaceBetween>
                </Alert>
              );
            }
          } else if (!enabled) {
            msg = intl.formatMessage(messages.confidenceOff);
          } else if (mode === 'integrated' && classPrompts.confidenceFallback) {
            // The class's own task prompt can leave its confidence to the standalone
            // Assessment step, which sends exactly this prompt.
            return (
              <Alert type="info">
                <FormattedMessage {...messages.confidenceStepClassFallback} />
              </Alert>
            );
          } else if (mode === 'integrated') {
            msg = intl.formatMessage(messages.confidenceIntegrated);
          } else {
            msg = `${intl.formatMessage(messages.confidenceSeparate)} ${bbox}`;
          }
          return <Alert type={selectedStep === 'confidence' && !enabled ? 'warning' : 'info'}>{msg}</Alert>;
        })()}

      {/* The preview is built in the browser from the class schema as stored, so
          some server-side transforms are not reflected exactly. Saying so is much
          cheaper — and much less likely to rot — than duplicating the Python
          transforms in TypeScript and keeping them in sync. Two are not shown at
          all (the instances[] wrap and the detection probe; both steps render the
          class schema and BOTH wrap it server-side, in
          ExtractionService._get_class_schema / AssessmentService._get_class_schema,
          so both previews diverge identically), and two ARE now reconstructed but
          are worth naming anyway: the forced toolSpec, whose property names are
          renamed on the wire, and the agentic system-prompt restatement, whose JSON
          comes from a generated Pydantic model rather than from the class. The
          setting names are passed as arguments: they are the labels the settings
          form and the schema editor show. */}
      {['extraction', 'confidence'].includes(selectedStep) &&
      (schemaDivergence.wrapped || schemaDivergence.probe || schemaDivergence.forcedTool || schemaDivergence.restatesSchema) ? (
        <Alert type="warning" header={intl.formatMessage(messages.divergenceHeader)}>
          <SpaceBetween size="xxs">
            {schemaDivergence.forcedTool && (
              <span>
                <FormattedMessage
                  {...messages.divergenceForcedTool}
                  values={{
                    setting: intl.formatMessage(messages.settingForcedTool),
                    pattern: TOOL_PROPERTY_NAME_PATTERN_TEXT,
                    count: renamedToolProperties.length,
                    strong,
                    code,
                  }}
                />
              </span>
            )}
            {schemaDivergence.restatesSchema && (
              <span>
                <FormattedMessage
                  {...messages.divergenceRestatesSchema}
                  values={{
                    setting: intl.formatMessage(messages.settingRestateSchema),
                    label: expectedSchemaLabel,
                    nullType: '{"type": "null"}',
                    strong,
                    code,
                  }}
                />
              </span>
            )}
            {schemaDivergence.wrapped && (
              <span>
                <FormattedMessage
                  {...messages.divergenceWrapped}
                  values={{ setting: intl.formatMessage(messages.settingMultiInstance), strong, code }}
                />
              </span>
            )}
            {schemaDivergence.probe && (
              <span>
                <FormattedMessage
                  {...messages.divergenceProbe}
                  values={{
                    setting: intl.formatMessage(messages.settingMultiInstanceDetection),
                    property: 'IDPDocumentInstanceCount',
                    strong,
                    code,
                  }}
                />
              </span>
            )}
            <span>
              <FormattedMessage {...messages.divergenceAuthoritative} />
            </span>
          </SpaceBetween>
        </Alert>
      ) : null}

      {/* Info about what's shown */}
      <Alert type="info" header={intl.formatMessage(messages.aboutHeader)}>
        <SpaceBetween size="xxs">
          <span>
            <FormattedMessage
              {...messages.aboutBody}
              values={{
                green: (chunks: React.ReactNode[]) => (
                  <span
                    style={{
                      backgroundColor: colorBackgroundStatusSuccess,
                      border: `1px solid ${colorBorderStatusSuccess}`,
                      padding: '1px 4px',
                      borderRadius: '3px',
                    }}
                  >
                    {chunks}
                  </span>
                ),
                yellow: (chunks: React.ReactNode[]) => (
                  <span
                    style={{
                      backgroundColor: colorBackgroundStatusWarning,
                      border: `1px solid ${colorBorderStatusWarning}`,
                      padding: '1px 4px',
                      borderRadius: '3px',
                    }}
                  >
                    {chunks}
                  </span>
                ),
              }}
            />
          </span>
        </SpaceBetween>
      </Alert>

      {/* Stats bar */}
      <PromptStats
        systemPrompt={renderedSystemPrompt}
        taskPrompt={renderedTaskPrompt}
        toolSpec={toolSpecWire}
        model={stepConfig.model || ''}
        modelFromClass={modelFromClass}
        builtInSystem={builtInSystem}
        outputSchema={outputSchema}
      />

      {/* Prompt display */}
      <Tabs
        tabs={[
          {
            id: 'task',
            label: intl.formatMessage(messages.tabTask, { count: estimateTokens(renderedTaskPrompt) }),
            content: (
              <SpaceBetween size="s">
                <Box float="right">
                  <CopyToClipboard
                    copyButtonAriaLabel={intl.formatMessage(messages.copyTaskAria)}
                    copySuccessText={intl.formatMessage(messages.copyTaskSuccess)}
                    copyErrorText={copyFailed}
                    textToCopy={renderedTaskPrompt}
                    variant="icon"
                  />
                </Box>
                <HighlightedPrompt text={renderedTaskPrompt} />
              </SpaceBetween>
            ),
          },
          {
            id: 'system',
            label: builtInSystem
              ? intl.formatMessage(messages.tabSystemBuiltIn)
              : intl.formatMessage(messages.tabSystem, { count: estimateTokens(renderedSystemPrompt) }),
            content: (
              <SpaceBetween size="s">
                {renderedSystemPrompt && (
                  <Box float="right">
                    <CopyToClipboard
                      copyButtonAriaLabel={intl.formatMessage(messages.copySystemAria)}
                      copySuccessText={intl.formatMessage(messages.copySystemSuccess)}
                      copyErrorText={copyFailed}
                      textToCopy={renderedSystemPrompt}
                      variant="icon"
                    />
                  </Box>
                )}
                {builtInSystem && (
                  <Alert type="info">
                    <FormattedMessage {...messages.systemBuiltIn} values={{ setting: 'extraction.system_prompt', code }} />
                  </Alert>
                )}
                {schemaDivergence.restatesSchema && (
                  <Box variant="small" color="text-body-secondary">
                    <FormattedMessage {...messages.systemRestated} values={{ label: expectedSchemaLabel, strong, code }} />
                  </Box>
                )}
                {/* In Advanced mode with no restatement there is nothing the preview
                    can show, and "no template configured" would be false. */}
                {(!builtInSystem || renderedSystemPrompt) && <HighlightedPrompt text={renderedSystemPrompt} />}
              </SpaceBetween>
            ),
          },
          // Shown only when a forced toolSpec is actually sent — Simple mode with
          // Schema Enforcement on. Advanced deliberately has no tab here: it always
          // sends a tool, but Strands builds that one from a generated Pydantic
          // model, so a "tool schema" rendered from the class schema would be a
          // guess. What Advanced puts in the prompt is covered by the System tab.
          ...(toolSpecText
            ? [
                {
                  id: 'tool-schema',
                  label: intl.formatMessage(messages.tabToolSchema, { count: estimateTokens(toolSpecWire) }),
                  content: (
                    <SpaceBetween size="s">
                      <Box float="right">
                        <CopyToClipboard
                          copyButtonAriaLabel={intl.formatMessage(messages.copyToolAria)}
                          copySuccessText={intl.formatMessage(messages.copyToolSuccess)}
                          copyErrorText={copyFailed}
                          textToCopy={toolSpecText}
                          variant="icon"
                        />
                      </Box>
                      <Box variant="small" color="text-body-secondary">
                        <FormattedMessage
                          {...messages.toolSchemaNote}
                          values={{
                            toolChoice: `toolChoice: {"tool": {"name": "${EXTRACTION_TOOL_NAME}"}}`,
                            pattern: TOOL_PROPERTY_NAME_PATTERN_TEXT,
                            count: renamedToolProperties.length,
                            names: `${renamedToolProperties.slice(0, 5).join(', ')}${renamedToolProperties.length > 5 ? ', …' : ''}`,
                            strong,
                            code,
                          }}
                        />
                      </Box>
                      <div className="prompt-preview-content" style={{ fontSize: '12px' }}>
                        {toolSpecText}
                      </div>
                    </SpaceBetween>
                  ),
                },
              ]
            : []),
          {
            id: 'raw-task',
            label: intl.formatMessage(messages.tabRawTask),
            content: (
              <SpaceBetween size="s">
                <Box float="right">
                  <CopyToClipboard
                    copyButtonAriaLabel={intl.formatMessage(messages.copyRawTaskAria)}
                    copySuccessText={intl.formatMessage(messages.copyRawSuccess)}
                    copyErrorText={copyFailed}
                    textToCopy={rawTaskPrompt}
                    variant="icon"
                  />
                </Box>
                <div className="prompt-preview-content" style={{ color: colorTextBodySecondary }}>
                  {rawTaskPrompt || (
                    <Box color="text-body-secondary">
                      <span style={{ fontStyle: 'italic' }}>
                        <FormattedMessage {...messages.noTaskTemplate} />
                      </span>
                    </Box>
                  )}
                </div>
              </SpaceBetween>
            ),
          },
          {
            id: 'raw-system',
            label: intl.formatMessage(messages.tabRawSystem),
            content: (
              <SpaceBetween size="s">
                <Box float="right">
                  <CopyToClipboard
                    copyButtonAriaLabel={intl.formatMessage(messages.copyRawSystemAria)}
                    copySuccessText={intl.formatMessage(messages.copyRawSuccess)}
                    copyErrorText={copyFailed}
                    textToCopy={rawSystemPrompt}
                    variant="icon"
                  />
                </Box>
                {builtInSystem && rawSystemPrompt && (
                  <Box variant="small" color="text-body-secondary">
                    <FormattedMessage {...messages.rawSystemNotSent} />
                  </Box>
                )}
                <div className="prompt-preview-content" style={{ color: colorTextBodySecondary }}>
                  {rawSystemPrompt || (
                    <Box color="text-body-secondary">
                      <span style={{ fontStyle: 'italic' }}>
                        <FormattedMessage {...messages.noSystemTemplate} />
                      </span>
                    </Box>
                  )}
                </div>
              </SpaceBetween>
            ),
          },
        ]}
      />

      {/* Legend */}
      {needsClassSelection && selectedClass && (
        <Container header={<Header variant="h3">{intl.formatMessage(messages.substitutionHeader)}</Header>}>
          <SpaceBetween size="s">
            <Box variant="h4">
              <FormattedMessage
                {...messages.substitutionSchemaHeading}
                values={{ placeholder: '{ATTRIBUTE_NAMES_AND_DESCRIPTIONS}', className: getClassId(selectedClass) }}
              />
            </Box>
            <Box variant="small" color="text-body-secondary">
              <FormattedMessage {...messages.substitutionSchemaBody} />
            </Box>
            <div className="prompt-preview-content" style={{ height: '300px', fontSize: '12px' }}>
              {formatSchemaForPrompt(selectedClass)}
            </div>
          </SpaceBetween>
        </Container>
      )}

      {selectedStep === 'classification' && classes.length > 0 && (
        <Container header={<Header variant="h3">{intl.formatMessage(messages.substitutionHeader)}</Header>}>
          <SpaceBetween size="s">
            <Box variant="h4">
              <FormattedMessage {...messages.substitutionClassListHeading} values={{ placeholder: '{CLASS_NAMES_AND_DESCRIPTIONS}' }} />
            </Box>
            <Box variant="small" color="text-body-secondary">
              <FormattedMessage {...messages.substitutionClassListBody} />
            </Box>
            <div className="prompt-preview-content" style={{ height: '200px', fontSize: '12px' }}>
              {formatClassNamesAndDescriptions(classes)}
            </div>

            <Box variant="h4">
              <FormattedMessage
                {...messages.substitutionAttributesHeading}
                values={{ placeholder: '{CLASS_AND_ATTRIBUTE_NAMES_AND_DESCRIPTIONS}' }}
              />
            </Box>
            <Box variant="small" color="text-body-secondary">
              <FormattedMessage
                {...messages.substitutionAttributesBody}
                values={{
                  cap: MAX_ATTRIBUTES_PER_CLASS,
                  marker: '...(+N more)',
                  strong,
                  em,
                  code,
                  link: (chunks: React.ReactNode[]) => (
                    <a href={ISSUE_262_URL} target="_blank" rel="noopener noreferrer">
                      {chunks}
                    </a>
                  ),
                }}
              />
            </Box>
            <div className="prompt-preview-content" style={{ height: '200px', fontSize: '12px' }}>
              {formatClassAndAttributeNamesAndDescriptions(classes)}
            </div>
          </SpaceBetween>
        </Container>
      )}
    </SpaceBetween>
  );
};

export default PromptPreview;
