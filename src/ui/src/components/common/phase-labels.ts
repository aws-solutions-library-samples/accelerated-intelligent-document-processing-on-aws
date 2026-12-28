// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The names of the processing phases the stack meters, for every table that lists cost by phase,
 * such as the Context column of Reports › Estimated Cost on the document page. A phase is stored
 * as its metering context, such as `Extraction` or `BDAProject`; the context is the key everything
 * matches and sorts on, so only the display is worded. English shows the phase as metered.
 */
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

export const phaseMessages = defineMessages<Record<string, NoMessageValues>>({
  BDAProject: {
    id: 'documents.estimatedCost.phase.bdaProject',
    defaultMessage: 'BDAProject',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the Bedrock Data Automation project that processed the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  TextractInsights: {
    id: 'documents.estimatedCost.phase.textractInsights',
    defaultMessage: 'TextractInsights',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for Textract Insights, the Textract-based processing of the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  OCR: {
    id: 'documents.estimatedCost.phase.ocr',
    defaultMessage: 'OCR',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for text recognition (OCR) of the pages. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Classification: {
    id: 'documents.estimatedCost.phase.classification',
    defaultMessage: 'Classification',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for classifying the document, or its pages, in one step. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Splitting: {
    id: 'documents.estimatedCost.phase.splitting',
    defaultMessage: 'Splitting',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for finding where the document splits into sections, in the split-then-classify strategy. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  SectionClassification: {
    id: 'documents.estimatedCost.phase.sectionClassification',
    defaultMessage: 'SectionClassification',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for classifying each section, in the split-then-classify strategy. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Extraction: {
    id: 'documents.estimatedCost.phase.extraction',
    defaultMessage: 'Extraction',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for extracting the data fields from each section. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Summarization: {
    id: 'documents.estimatedCost.phase.summarization',
    defaultMessage: 'Summarization',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for summarizing the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Assessment: {
    id: 'documents.estimatedCost.phase.assessment',
    defaultMessage: 'Assessment',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for assessing the confidence of the extracted data. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ChatWithDocument: {
    id: 'documents.estimatedCost.phase.chatWithDocument',
    defaultMessage: 'ChatWithDocument',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the chat about this document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  RuleValidation: {
    id: 'documents.estimatedCost.phase.ruleValidation',
    defaultMessage: 'RuleValidation',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for validating the document against policy rules. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  RulesDiscovery: {
    id: 'documents.estimatedCost.phase.rulesDiscovery',
    defaultMessage: 'RulesDiscovery',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for discovering rules from policy documents. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ExtractionCorrection: {
    id: 'documents.estimatedCost.phase.extractionCorrection',
    defaultMessage: 'ExtractionCorrection',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for correcting an extraction. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  SchemaAuthor: {
    id: 'documents.estimatedCost.phase.schemaAuthor',
    defaultMessage: 'SchemaAuthor',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the assistant that writes the document schema. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ClassesDiscovery: {
    id: 'documents.estimatedCost.phase.classesDiscovery',
    defaultMessage: 'ClassesDiscovery',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for discovering document classes. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ClassesDiscoveryWithGroundTruth: {
    id: 'documents.estimatedCost.phase.classesDiscoveryWithGroundTruth',
    defaultMessage: 'ClassesDiscoveryWithGroundTruth',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for discovering document classes from ground-truth examples. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  CatalogMatch: {
    id: 'documents.estimatedCost.phase.catalogMatch',
    defaultMessage: 'CatalogMatch',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for matching extracted values to a catalog. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  AutoDetectSections: {
    id: 'documents.estimatedCost.phase.autoDetectSections',
    defaultMessage: 'AutoDetectSections',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for detecting the sections of a document automatically. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Evaluation: {
    id: 'documents.estimatedCost.phase.evaluation',
    defaultMessage: 'Evaluation',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for comparing the extracted data with the baseline in an evaluation. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ExtractionEscalation: {
    id: 'documents.estimatedCost.phase.extractionEscalation',
    defaultMessage: 'ExtractionEscalation',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the second extraction attempt that checks a result that failed validation. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  SectionVectors: {
    id: 'documents.estimatedCost.phase.sectionVectors',
    defaultMessage: 'SectionVectors',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the embeddings that store and search the sections of the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Workflows: {
    id: 'documents.estimatedCost.phase.workflows',
    defaultMessage: 'Workflows',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the steps of a case workflow that ran for the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Routing: {
    id: 'documents.estimatedCost.phase.routing',
    defaultMessage: 'Routing',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for routing the document after processing. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ApplyReviewChanges: {
    id: 'documents.estimatedCost.phase.applyReviewChanges',
    defaultMessage: 'ApplyReviewChanges',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for applying the changes from a human review to the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  PolicyClassification: {
    id: 'documents.estimatedCost.phase.policyClassification',
    defaultMessage: 'PolicyClassification',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for classifying the document against policy rules. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Z3ValueExtraction: {
    id: 'documents.estimatedCost.phase.z3ValueExtraction',
    defaultMessage: 'Z3ValueExtraction',
    description:
      'A processing phase, as a table of cost by phase names it: for example in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for extracting, from every section, the values a policy rule checked with the Z3 solver needs. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
});

/** A phase as its label: its message for a context the map holds, the context as metered for any other. */
export const phaseLabel = (context: string, intl: Pick<IntlShape, 'formatMessage'>): string =>
  Object.hasOwn(phaseMessages, context) ? intl.formatMessage(phaseMessages[context]) : context;
