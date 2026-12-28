// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React, { useEffect, useState } from 'react';
import { Box, StatusIndicator, Table } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';

import usePricing from '../../hooks/use-pricing';
import { pricingUnitLabel } from '../common/pricing-unit-labels';
import { describePromptCache, summarizeCacheUsage } from '../common/promptCacheModel';
import type { PromptCacheDescription } from '../common/promptCacheModel';
import { priceMetering } from './metering-cost';
import type { PricingLookup } from './pricing';
import { toPricingLookup } from '../pricing-layout/price-format';
import { formatUnitCostUsd } from '../test-studio/formatCost';
import { useFormatters } from '../../i18n/format';

const logger = new ConsoleLogger('MeteringTable');

interface MeteringRowItem {
  context: string;
  serviceApi: string;
  unit: string;
  value: string;
  unitCost: string;
  cost: string;
  costValue: number;
  isTotal: boolean;
  isSubtotal: boolean;
  note?: string;
  // Per-phase prompt-cache verdict, shown on the phase's subtotal row (#780).
  cacheNote?: PromptCacheDescription;
}

interface PricingUnit {
  name: string;
  price: number;
}

interface PricingItem {
  name: string;
  units: PricingUnit[];
}

export interface PricingData {
  pricing: PricingItem[];
}

interface MeteringTableProps {
  meteringData: Record<string, Record<string, unknown>> | null;
  preCalculatedTotals?: { totalCost: number; costPerPage: number };
}

const messages = defineMessages<{
  loadingPricing: NoMessageValues;
  columnContext: NoMessageValues;
  columnServiceApi: NoMessageValues;
  columnUnit: NoMessageValues;
  columnValue: NoMessageValues;
  columnUnitCost: NoMessageValues;
  columnCost: NoMessageValues;
  unpricedUnitCost: NoMessageValues;
  unpricedCost: NoMessageValues;
  subtotal: { readonly context: string };
  total: NoMessageValues;
  costCell: { readonly label: string; readonly cost: string };
}>({
  loadingPricing: {
    id: 'documents.estimatedCost.loadingPricing',
    defaultMessage: 'Loading pricing data...',
    description: "Shown in Reports › Estimated Cost on the document page while the stack's pricing loads.",
  },
  columnContext: {
    id: 'documents.estimatedCost.column.context',
    defaultMessage: 'Context',
    description:
      'Column header of the cost table in Reports › Estimated Cost on the document page: the processing phase a line was metered in, such as Extraction.',
  },
  columnServiceApi: {
    id: 'documents.estimatedCost.column.serviceApi',
    defaultMessage: 'Service/Api',
    description:
      "Column header of the cost table in Reports › Estimated Cost on the document page: the service a line was metered for, with its API or model, such as textract/analyze_document. A phase's subtotal row shows its prompt-cache note in this column.",
  },
  columnUnit: {
    id: 'documents.estimatedCost.column.unit',
    defaultMessage: 'Unit',
    description:
      'Column header of the cost table in Reports › Estimated Cost on the document page: what a line counts, such as inputTokens.',
  },
  columnValue: {
    id: 'documents.estimatedCost.column.value',
    defaultMessage: 'Value',
    description: 'Column header of the cost table in Reports › Estimated Cost on the document page: how many units a line metered.',
  },
  columnUnitCost: {
    id: 'documents.estimatedCost.column.unitCost',
    defaultMessage: 'Unit Cost',
    description: "Column header of the cost table in Reports › Estimated Cost on the document page: the stack's price for one unit.",
  },
  columnCost: {
    id: 'documents.estimatedCost.column.cost',
    defaultMessage: 'Estimated Cost',
    description:
      "Column header of the cost table in Reports › Estimated Cost on the document page: a line's cost, and the subtotal and total rows' amounts.",
  },
  unpricedUnitCost: {
    id: 'documents.estimatedCost.unpricedUnitCost',
    defaultMessage: 'None',
    description:
      "Unit Cost cell of a line in Reports › Estimated Cost on the document page when the stack's pricing has no price for its unit. The line is left out of every total.",
  },
  unpricedCost: {
    id: 'documents.estimatedCost.unpricedCost',
    defaultMessage: 'N/A',
    description:
      "Estimated Cost cell of a line in Reports › Estimated Cost on the document page when the stack's pricing has no price for its unit. The line is left out of every total.",
  },
  subtotal: {
    id: 'documents.estimatedCost.subtotal',
    defaultMessage: '{context} Subtotal',
    description:
      "Label of a phase's subtotal row in the Estimated Cost column of Reports › Estimated Cost on the document page, before the amount. {context} is the phase as in the Context column, such as Extraction.",
  },
  total: {
    id: 'documents.estimatedCost.total',
    defaultMessage: 'Total',
    description:
      "Label of the document's total row in the Estimated Cost column of Reports › Estimated Cost on the document page, before the amount.",
  },
  costCell: {
    id: 'documents.estimatedCost.costCell',
    defaultMessage: '{label}: {cost}',
    description:
      'A subtotal or total cell of the Estimated Cost column in Reports › Estimated Cost on the document page. {label} is the row\'s label, such as "Extraction Subtotal" or "Total", and {cost} its amount in US dollars, formatted for the UI language.',
  },
});

const phaseMessages = defineMessages<Record<string, NoMessageValues>>({
  BDAProject: {
    id: 'documents.estimatedCost.phase.bdaProject',
    defaultMessage: 'BDAProject',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the Bedrock Data Automation project that processed the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  TextractInsights: {
    id: 'documents.estimatedCost.phase.textractInsights',
    defaultMessage: 'TextractInsights',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for Textract Insights, the Textract-based processing of the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  OCR: {
    id: 'documents.estimatedCost.phase.ocr',
    defaultMessage: 'OCR',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for text recognition (OCR) of the pages. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Classification: {
    id: 'documents.estimatedCost.phase.classification',
    defaultMessage: 'Classification',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for classifying the document, or its pages, in one step. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Splitting: {
    id: 'documents.estimatedCost.phase.splitting',
    defaultMessage: 'Splitting',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for finding where the document splits into sections, in the split-then-classify strategy. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  SectionClassification: {
    id: 'documents.estimatedCost.phase.sectionClassification',
    defaultMessage: 'SectionClassification',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for classifying each section, in the split-then-classify strategy. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Extraction: {
    id: 'documents.estimatedCost.phase.extraction',
    defaultMessage: 'Extraction',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for extracting the data fields from each section. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Summarization: {
    id: 'documents.estimatedCost.phase.summarization',
    defaultMessage: 'Summarization',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for summarizing the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Assessment: {
    id: 'documents.estimatedCost.phase.assessment',
    defaultMessage: 'Assessment',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for assessing the confidence of the extracted data. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ChatWithDocument: {
    id: 'documents.estimatedCost.phase.chatWithDocument',
    defaultMessage: 'ChatWithDocument',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the chat about this document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  RuleValidation: {
    id: 'documents.estimatedCost.phase.ruleValidation',
    defaultMessage: 'RuleValidation',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for validating the document against policy rules. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  RulesDiscovery: {
    id: 'documents.estimatedCost.phase.rulesDiscovery',
    defaultMessage: 'RulesDiscovery',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for discovering rules from policy documents. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ExtractionCorrection: {
    id: 'documents.estimatedCost.phase.extractionCorrection',
    defaultMessage: 'ExtractionCorrection',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for correcting an extraction. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  SchemaAuthor: {
    id: 'documents.estimatedCost.phase.schemaAuthor',
    defaultMessage: 'SchemaAuthor',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the assistant that writes the document schema. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ClassesDiscovery: {
    id: 'documents.estimatedCost.phase.classesDiscovery',
    defaultMessage: 'ClassesDiscovery',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for discovering document classes. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ClassesDiscoveryWithGroundTruth: {
    id: 'documents.estimatedCost.phase.classesDiscoveryWithGroundTruth',
    defaultMessage: 'ClassesDiscoveryWithGroundTruth',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for discovering document classes from ground-truth examples. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  CatalogMatch: {
    id: 'documents.estimatedCost.phase.catalogMatch',
    defaultMessage: 'CatalogMatch',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for matching extracted values to a catalog. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  AutoDetectSections: {
    id: 'documents.estimatedCost.phase.autoDetectSections',
    defaultMessage: 'AutoDetectSections',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for detecting the sections of a document automatically. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Evaluation: {
    id: 'documents.estimatedCost.phase.evaluation',
    defaultMessage: 'Evaluation',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for comparing the extracted data with the baseline in an evaluation. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ExtractionEscalation: {
    id: 'documents.estimatedCost.phase.extractionEscalation',
    defaultMessage: 'ExtractionEscalation',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the second extraction attempt that checks a result that failed validation. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  SectionVectors: {
    id: 'documents.estimatedCost.phase.sectionVectors',
    defaultMessage: 'SectionVectors',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the embeddings that store and search the sections of the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Workflows: {
    id: 'documents.estimatedCost.phase.workflows',
    defaultMessage: 'Workflows',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for the steps of a case workflow that ran for the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  Routing: {
    id: 'documents.estimatedCost.phase.routing',
    defaultMessage: 'Routing',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for routing the document after processing. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  ApplyReviewChanges: {
    id: 'documents.estimatedCost.phase.applyReviewChanges',
    defaultMessage: 'ApplyReviewChanges',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for applying the changes from a human review to the document. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
  PolicyClassification: {
    id: 'documents.estimatedCost.phase.policyClassification',
    defaultMessage: 'PolicyClassification',
    description:
      'A processing phase in the Context column of Reports › Estimated Cost on the document page, and before Subtotal on its subtotal row. The phase is the cost metered for classifying the document against policy rules. English shows the phase as metered; a translation spells it out as a short readable label.',
  },
});

/** A phase as its label: its message for a context the map holds, the context as metered for any other. */
const phaseLabel = (context: string, intl: Pick<IntlShape, 'formatMessage'>): string =>
  Object.hasOwn(phaseMessages, context) ? intl.formatMessage(phaseMessages[context]) : context;

// A cell's text wraps between words, never inside one, and a long label (« Sous-total Détection
// automatique des sections : ») takes more lines instead of running past the cell's edge.
// shortcut: a single word wider than the cell still overflows; widen the column then.
const WRAP_AT_WORDS: React.CSSProperties = { whiteSpace: 'normal', overflowWrap: 'normal', wordBreak: 'normal', minWidth: 0 };

// Helper function to format cost cells
const formatCostCell = (rowItem: MeteringRowItem): React.JSX.Element | string => {
  if (rowItem.isTotal) {
    return (
      <Box fontWeight="bold">
        <div style={WRAP_AT_WORDS}>
          <FormattedMessage {...messages.costCell} values={{ label: String(rowItem.note), cost: rowItem.cost }} />
        </div>
      </Box>
    );
  }
  if (rowItem.isSubtotal) {
    return (
      <Box fontWeight="bold" color="text-body-secondary">
        <div style={WRAP_AT_WORDS}>
          <FormattedMessage {...messages.costCell} values={{ label: String(rowItem.note), cost: rowItem.cost }} />
        </div>
      </Box>
    );
  }
  return rowItem.cost;
};

// The phases in pipeline order: sort keys matched against the context as metered, never shown.
const PHASE_ORDER = [
  'BDAProject',
  'TextractInsights',
  'OCR',
  'Classification',
  'Splitting',
  'SectionClassification',
  'Extraction',
  'Summarization',
];

// Component to display metering information in a table
// Floors for the metering table's short-valued columns, in px. With none, a narrow
// window shrank them below their own one-word contents and Cloudscape wrapped inside
// the word ("Contex t", "Classifi cation", "gb_second s"); the table now scrolls
// horizontally instead. Service/Api, the long column, keeps the remaining width.
const METERING_COLUMN_MIN_WIDTH = { context: 130, unit: 150, value: 100, unitCost: 130, cost: 130 } as const;

const MeteringTable = ({ meteringData, preCalculatedTotals }: MeteringTableProps): React.JSX.Element | null => {
  // Use usePricing hook to get pricing data from the new separate pricing config
  const { pricing, nonChargeableUnits, loading } = usePricing();
  const { locale, formatUsDollars, formatNumber } = useFormatters();
  const intl = useIntl();
  const [pricingData, setPricingData] = useState<PricingLookup>({});
  // We no longer use a default unit cost, showing "None" instead

  useEffect(() => {
    // The one lookup the cost panels share (see price-format.ts): a price the cost
    // reports cannot read is left out, so the unit reads as unpriced here too.
    const pricingLookup = toPricingLookup(pricing);
    if (pricingLookup) {
      setPricingData(pricingLookup);
      logger.debug('Pricing data initialized:', pricingLookup);
    }
  }, [pricing]);

  if (!meteringData) {
    return null;
  }

  if (loading) {
    return (
      <Box>
        <FormattedMessage {...messages.loadingPricing} />
      </Box>
    );
  }

  // Transform metering data into table rows with context parsing
  const { rows, contextTotals, totalCost } = priceMetering(meteringData, pricingData, nonChargeableUnits);
  const rawTableItems: MeteringRowItem[] = rows.map(({ context, serviceApi, unit, value, unitPrice, cost }) => ({
    context,
    serviceApi,
    unit,
    // Display only: the cost is priced from the number above, and nothing exports this cell.
    // Up to six fraction digits, so a small gb_seconds count does not read 0.
    value: formatNumber(value, { maximumFractionDigits: 6 }),
    // The same adaptive rule as Test Studio's cost table, so one price renders one way on both screens.
    unitCost: unitPrice !== null ? formatUnitCostUsd(unitPrice, locale) : intl.formatMessage(messages.unpricedUnitCost),
    cost: unitPrice !== null ? formatUsDollars(cost, { fractionDigits: 4 }) : intl.formatMessage(messages.unpricedCost),
    costValue: cost,
    isTotal: false,
    isSubtotal: false,
  }));

  // Group items by context and add subtotals
  const tableItems: MeteringRowItem[] = [];
  // A null-prototype record, because the context comes from stored metering keys:
  // on a plain object a context named `constructor`, `toString` or `__proto__`
  // reads the inherited member, and `.push` on it throws.
  const contextGroups: Record<string, MeteringRowItem[]> = Object.create(null) as Record<string, MeteringRowItem[]>;

  // Group raw items by context
  rawTableItems.forEach((item) => {
    if (!Object.prototype.hasOwnProperty.call(contextGroups, item.context)) {
      contextGroups[item.context] = [];
    }
    contextGroups[item.context].push(item);
  });

  // Sort contexts in pipeline order. 'Splitting' and 'SectionClassification' are the two
  // halves of the split-then-classify strategy (classification.strategy: split_then_classify) and
  // appear in place of 'Classification', never alongside it — they sit where it
  // sits so the cost table reads in pipeline order either way.
  const sortedContexts = Object.keys(contextGroups).sort((a, b) => {
    const aIndex = PHASE_ORDER.indexOf(a);
    const bIndex = PHASE_ORDER.indexOf(b);

    // If both contexts are in the predefined order, sort by their position
    if (aIndex !== -1 && bIndex !== -1) {
      return aIndex - bIndex;
    }

    // If only one context is in the predefined order, it comes first
    if (aIndex !== -1) return -1;
    if (bIndex !== -1) return 1;

    // If neither context is in the predefined order, sort alphabetically
    return a.localeCompare(b);
  });

  sortedContexts.forEach((context) => {
    // Add all items for this context
    tableItems.push(...contextGroups[context]);

    // Add subtotal row for this context, carrying the phase's prompt-cache
    // verdict: the cache units are priced above, but a row of numbers does not
    // say whether the cache point did anything (#780).
    const contextTotal = contextTotals[context] || 0;
    const cacheSummary = context ? summarizeCacheUsage(meteringData as Record<string, unknown>, context, { exact: true }) : null;
    tableItems.push({
      context: '',
      serviceApi: '',
      unit: '',
      value: '',
      unitCost: '',
      cost: formatUsDollars(contextTotal, { fractionDigits: 4 }),
      costValue: contextTotal,
      isTotal: false,
      isSubtotal: true,
      note: intl.formatMessage(messages.subtotal, { context: phaseLabel(context, intl) }),
      cacheNote:
        cacheSummary && cacheSummary.state !== 'no-cache-data'
          ? describePromptCache(cacheSummary, { phaseOnly: true, context }, intl)
          : undefined,
    });
  });

  // Use preCalculatedTotals if provided, otherwise calculate locally
  const finalTotalCost = preCalculatedTotals ? preCalculatedTotals.totalCost : totalCost;

  // Add overall total row
  tableItems.push({
    context: '',
    serviceApi: '',
    unit: '',
    value: '',
    unitCost: '',
    cost: formatUsDollars(finalTotalCost, { fractionDigits: 4 }),
    costValue: finalTotalCost,
    isTotal: true,
    isSubtotal: false,
    note: intl.formatMessage(messages.total),
  });

  return (
    <Table
      columnDefinitions={[
        {
          id: 'context',
          header: intl.formatMessage(messages.columnContext),
          minWidth: METERING_COLUMN_MIN_WIDTH.context,
          cell: (rowItem: MeteringRowItem) => phaseLabel(rowItem.context, intl),
        },
        {
          id: 'serviceApi',
          header: intl.formatMessage(messages.columnServiceApi),
          cell: (rowItem: MeteringRowItem) =>
            rowItem.cacheNote ? (
              <Box fontSize="body-s">
                <StatusIndicator type={rowItem.cacheNote.indicator}>
                  {/* The status indicator breaks anywhere (word-break: break-word); the span puts it back to between words. */}
                  <span style={WRAP_AT_WORDS}>{rowItem.cacheNote.headline}</span>
                </StatusIndicator>
                <Box fontSize="body-s" color="text-body-secondary">
                  <div style={WRAP_AT_WORDS}>{rowItem.cacheNote.detail}</div>
                </Box>
              </Box>
            ) : (
              rowItem.serviceApi
            ),
        },
        {
          id: 'unit',
          header: intl.formatMessage(messages.columnUnit),
          minWidth: METERING_COLUMN_MIN_WIDTH.unit,
          cell: (rowItem: MeteringRowItem) => pricingUnitLabel(rowItem.unit, intl),
        },
        {
          id: 'value',
          header: intl.formatMessage(messages.columnValue),
          minWidth: METERING_COLUMN_MIN_WIDTH.value,
          cell: (rowItem: MeteringRowItem) => rowItem.value,
        },
        {
          id: 'unitCost',
          header: intl.formatMessage(messages.columnUnitCost),
          minWidth: METERING_COLUMN_MIN_WIDTH.unitCost,
          cell: (rowItem: MeteringRowItem) => rowItem.unitCost,
        },
        {
          id: 'cost',
          header: intl.formatMessage(messages.columnCost),
          minWidth: METERING_COLUMN_MIN_WIDTH.cost,
          cell: formatCostCell,
        },
      ]}
      // Always at least the total row, and never in a loading state (the pricing's
      // loading text above replaces the table), so it needs no empty or loading text.
      items={tableItems}
      sortingDisabled
      wrapLines
      stripedRows
    />
  );
};

export default MeteringTable;
