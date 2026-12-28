// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The names of the units the stack prices and meters, shared by the tables that show costs or
 * prices, such as the Unit column of Reports › Estimated Cost on the document page. The units are
 * stored as codes in `config_library/pricing.yaml` and in the metering of each document; the codes
 * are the keys everything matches on, so only the display is worded. English shows the unit as
 * stored.
 */
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

export const pricingUnitMessages = defineMessages<Record<string, NoMessageValues>>({
  cacheReadInputTokens: {
    id: 'common.pricingUnit.cacheReadInputTokens',
    defaultMessage: 'cacheReadInputTokens',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one input token read from the prompt cache. English shows the unit as stored; a translation gives it a readable name.',
  },
  cacheWriteInputTokens: {
    id: 'common.pricingUnit.cacheWriteInputTokens',
    defaultMessage: 'cacheWriteInputTokens',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one input token written to the prompt cache. English shows the unit as stored; a translation gives it a readable name.',
  },
  documents: {
    id: 'common.pricingUnit.documents',
    defaultMessage: 'documents',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one document. English shows the unit as stored; a translation gives it a readable name.',
  },
  gb_seconds: {
    id: 'common.pricingUnit.gbSeconds',
    defaultMessage: 'gb_seconds',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one GB-second of Lambda compute (one gigabyte of memory for one second). English shows the unit as stored; a translation gives it a readable name.',
  },
  inputTokens: {
    id: 'common.pricingUnit.inputTokens',
    defaultMessage: 'inputTokens',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one input token sent to a model. English shows the unit as stored; a translation gives it a readable name.',
  },
  outputTokens: {
    id: 'common.pricingUnit.outputTokens',
    defaultMessage: 'outputTokens',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one output token a model returned. English shows the unit as stored; a translation gives it a readable name.',
  },
  pages: {
    id: 'common.pricingUnit.pages',
    defaultMessage: 'pages',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one page. English shows the unit as stored; a translation gives it a readable name.',
  },
  requests: {
    id: 'common.pricingUnit.requests',
    defaultMessage: 'requests',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one request. English shows the unit as stored; a translation gives it a readable name.',
  },
  totalTokens: {
    id: 'common.pricingUnit.totalTokens',
    defaultMessage: 'totalTokens',
    description:
      'A unit of cost, as a table of costs or prices names it: for example in the Unit column of Reports › Estimated Cost on the document page. What one unit counts: one token, input and output together. English shows the unit as stored; a translation gives it a readable name.',
  },
});

/** A pricing unit as its label: its message for a unit the map holds, the unit as stored for any other. */
export const pricingUnitLabel = (unit: string, intl: Pick<IntlShape, 'formatMessage'>): string =>
  Object.hasOwn(pricingUnitMessages, unit) ? intl.formatMessage(pricingUnitMessages[unit]) : unit;
