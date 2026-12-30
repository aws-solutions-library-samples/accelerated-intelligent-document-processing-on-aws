// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The schema editors' option lists (`constants/schemaConstants.ts`): each label and description is a
 * message, formatted where the option is shown. In English every one reads as the literal it replaced
 * (including the URI template format, whose braces are escaped in ICU), model ids stay as they are, and
 * under `fr-CA` each comes from the catalog.
 */
import { describe, expect, it, vi } from 'vitest';
import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { createIntl, type MessageDescriptor } from 'react-intl';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import {
  DECISION_QUESTION_TYPE_OPTIONS,
  EVALUATION_METHOD_OPTIONS,
  EXTRACTION_MODEL_OVERRIDE_OPTIONS,
  FORMAT_OPTIONS,
  MODEL_OVERRIDE_DEFAULT_LABEL,
  TYPE_OPTIONS,
  VALIDATION_ENGINE_OPTIONS,
  localizeOption,
  localizeOptions,
} from '../../../constants/schemaConstants';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const en = createIntl({ locale: 'en' });
const fr = createIntl({ locale: 'fr-CA', messages: markedCatalog() as Record<string, MessageFormatElement[]> });

const TYPES = [
  ['string', 'String'],
  ['number', 'Number'],
  ['integer', 'Integer'],
  ['boolean', 'Boolean'],
  ['object', 'Object'],
  ['array', 'Array'],
  ['null', 'Null'],
];

const ENGINES = [
  ['llm', 'Semantic (LLM)'],
  ['z3', 'Symbolic (Z3)'],
];

const METHODS = [
  ['EXACT', 'Exact', 'Character-by-character match after normalization'],
  ['NUMERIC_EXACT', 'Numeric Exact', 'Numeric comparison (currency/format normalized)'],
  ['FUZZY', 'Fuzzy', 'Allows minor formatting variations'],
  ['LEVENSHTEIN', 'Levenshtein', 'String distance-based matching'],
  ['SEMANTIC', 'Semantic', 'Embedding-based meaning comparison'],
  ['DATE', 'Date', 'Format-insensitive date matching (e.g. 01/05/2024 = 2024-01-05)'],
  ['LLM', 'LLM', 'AI-powered functional equivalence'],
  ['HUNGARIAN', 'Hungarian', 'Optimal matching for arrays of objects (List[Object] only)'],
];

const FORMATS = [
  ['', 'None', 'No format validation'],
  ['date', 'Date (e.g., 2024-12-25)', 'ISO 8601 date: YYYY-MM-DD'],
  ['time', 'Time (e.g., 14:30:00)', 'ISO 8601 time: HH:MM:SS'],
  ['date-time', 'Date-Time (e.g., 2024-12-25T14:30:00Z)', 'ISO 8601 date-time'],
  ['duration', 'Duration (e.g., P3Y6M4D)', 'ISO 8601 duration'],
  ['email', 'Email (e.g., user@example.com)', 'RFC 5321 email address'],
  ['idn-email', 'IDN Email (e.g., user@example.com)', 'Internationalized email'],
  ['hostname', 'Hostname (e.g., example.com)', 'RFC 1123 hostname'],
  ['idn-hostname', 'IDN Hostname (e.g., example.com)', 'Internationalized hostname'],
  ['ipv4', 'IPv4 (e.g., 192.168.1.1)', 'IPv4 address'],
  ['ipv6', 'IPv6 (e.g., 2001:db8::1)', 'IPv6 address'],
  ['uri', 'URI (e.g., https://example.com/path)', 'RFC 3986 URI'],
  ['uri-reference', 'URI Reference (e.g., /path/to/resource)', 'URI or relative reference'],
  ['iri', 'IRI (e.g., https://example.com/path)', 'Internationalized URI'],
  ['iri-reference', 'IRI Reference', 'IRI or relative reference'],
  ['uri-template', 'URI Template (e.g., /users/{id})', 'RFC 6570 URI template'],
  ['json-pointer', 'JSON Pointer (e.g., /foo/bar)', 'RFC 6901 JSON pointer'],
  ['relative-json-pointer', 'Relative JSON Pointer (e.g., 1/foo)', 'Relative JSON pointer'],
  ['regex', 'Regex (e.g., ^[a-z]+$)', 'ECMA-262 regular expression'],
  ['uuid', 'UUID (e.g., 550e8400-e29b-41d4-a716-446655440000)', 'RFC 4122 UUID'],
];

const QUESTIONS = [
  ['noul', 'Yes / no', 'Returns the probability the statement is true. Optional true and false criteria.'],
  ['choice', 'Choice', 'Picks one of 2 to 255 named options, each with a description.'],
  ['score', 'Score', 'Rates against 2 to 10 ordered levels, lowest first.'],
];

const english = (options: ReadonlyArray<{ label: MessageDescriptor; value: string; description?: MessageDescriptor }>) =>
  localizeOptions(en, options).map((o) => (o.description === undefined ? [o.value, o.label] : [o.value, o.label, o.description]));

describe('the schema editors’ option lists in English', () => {
  it('reads the JSON Schema type names as before', () => expect(english(TYPE_OPTIONS)).toEqual(TYPES));
  it('reads the validation engines as before', () => expect(english(VALIDATION_ENGINE_OPTIONS)).toEqual(ENGINES));
  it('reads the evaluation methods and their descriptions as before', () => expect(english(EVALUATION_METHOD_OPTIONS)).toEqual(METHODS));
  it('reads the JSON Schema formats as before, braces of the URI template included', () => {
    expect(english(FORMAT_OPTIONS)).toEqual(FORMATS);
  });
  it('reads the decision question types as before', () => expect(english(DECISION_QUESTION_TYPE_OPTIONS)).toEqual(QUESTIONS));

  it('keeps the other members of an option, such as which types a method is valid for', () => {
    const hungarian = localizeOptions(en, EVALUATION_METHOD_OPTIONS).find((o) => o.value === 'HUNGARIAN');
    expect(hungarian?.requiresStructuredItems).toBe(true);
    expect(hungarian?.validFor).toEqual(['array']);
  });

  it('shows a model id as it is and formats only the global default', () => {
    const options = localizeOptions(en, EXTRACTION_MODEL_OVERRIDE_OPTIONS);
    expect(options[0]).toEqual({ label: '(Use global default)', value: '' });
    expect(options.slice(1).every((o) => o.label === o.value)).toBe(true);
    expect(localizeOption(en, { label: 'us.amazon.nova-pro-v1:0', value: 'us.amazon.nova-pro-v1:0' }).label).toBe(
      'us.amazon.nova-pro-v1:0',
    );
    expect(en.formatMessage(MODEL_OVERRIDE_DEFAULT_LABEL)).toBe('(Use global default)');
  });
});

describe('the schema editors’ option lists under fr-CA', () => {
  const marked = (text: string) => `⟦${text}⟧`;

  it.each(TYPES)('marks the type %s from the catalog', (value, label) => {
    expect(localizeOptions(fr, TYPE_OPTIONS).find((o) => o.value === value)?.label).toBe(marked(label));
  });

  it.each(FORMATS)('marks the format %j and its description from the catalog', (value, label, description) => {
    const option = localizeOptions(fr, FORMAT_OPTIONS).find((o) => o.value === value);
    expect(option?.label).toBe(marked(label));
    expect(option?.description).toBe(marked(description));
  });

  it.each(METHODS)('marks the evaluation method %s and its description from the catalog', (value, label, description) => {
    const option = localizeOptions(fr, EVALUATION_METHOD_OPTIONS).find((o) => o.value === value);
    expect(option?.label).toBe(marked(label));
    expect(option?.description).toBe(marked(description));
  });

  it.each(ENGINES)('marks the validation engine %s from the catalog', (value, label) => {
    expect(localizeOptions(fr, VALIDATION_ENGINE_OPTIONS).find((o) => o.value === value)?.label).toBe(marked(label));
  });

  it.each(QUESTIONS)('marks the decision question type %s from the catalog', (value, label, description) => {
    const option = localizeOptions(fr, DECISION_QUESTION_TYPE_OPTIONS).find((o) => o.value === value);
    expect(option?.label).toBe(marked(label));
    expect(option?.description).toBe(marked(description));
  });

  it('marks the global default, and leaves model ids unmarked', () => {
    const options = localizeOptions(fr, EXTRACTION_MODEL_OVERRIDE_OPTIONS);
    expect(options[0].label).toBe(marked('(Use global default)'));
    expect(options[1].label).toBe(options[1].value);
  });
});
