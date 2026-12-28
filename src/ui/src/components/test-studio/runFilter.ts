// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio run list's filter: which fields it filters on, how each operator matches,
 * and how a filter is written to and read from the URL.
 *
 * Pure: the component supplies the labels and the date form, so everything here is tested
 * without rendering.
 *
 * Text values may hold wildcards: `*` matches any run of characters and `?` matches one,
 * case-insensitively (`Test Run ID = run-0*`, `Config Profile = claims-??`). Every other
 * character is literal, so a `.` or a `(` in a run id means itself. A value without wildcards
 * keeps the operator's ordinary meaning: `=` is exact and `:` is a case-insensitive substring.
 */

import type {
  PropertyFilterOperator,
  PropertyFilterOperatorExtended,
  PropertyFilterOperatorForm,
  PropertyFilterProperty,
  PropertyFilterQuery,
  PropertyFilterToken,
  PropertyFilterTokenGroup,
} from '@cloudscape-design/collection-hooks';

export type RunFilterKind = 'text' | 'number' | 'date';

/** The run fields the list filters on, each a field of the row and a column of the table. */
export const RUN_FILTER_FIELDS = {
  testRunId: 'text',
  testSetName: 'text',
  configVersion: 'text',
  status: 'text',
  context: 'text',
  filesCount: 'number',
  createdAt: 'date',
  completedAt: 'date',
} as const satisfies Record<string, RunFilterKind>;

export type RunFilterKey = keyof typeof RUN_FILTER_FIELDS;

/** The fields whose values are few enough to offer as suggestions. */
export const SUGGESTED_RUN_FILTER_KEYS = ['status', 'configVersion', 'testSetName'] as const satisfies readonly RunFilterKey[];

export const OPERATORS: Record<RunFilterKind, readonly PropertyFilterOperator[]> = {
  text: ['=', '!=', ':', '!:'],
  number: ['=', '!=', '<', '<=', '>', '>='],
  date: ['=', '!=', '<', '<=', '>', '>='],
};

/** Free text, a token with no property, matches any text field. */
const FREE_TEXT_OPERATORS: readonly PropertyFilterOperator[] = [':', '!:'];

// ---------------------------------------------------------------------------
// Text, with wildcards
// ---------------------------------------------------------------------------

const asText = (value: unknown): string => (value === null || value === undefined ? '' : String(value));

/** Whether a filter value uses `*` or `?`. */
export const hasWildcards = (pattern: string): boolean => /[*?]/.test(pattern);

/**
 * Whether all of `text` matches `pattern`, where `*` is any run of characters and `?` exactly
 * one, case-insensitively; every other character, `.` and `(` included, stands for itself.
 *
 * Not a regular expression: a pattern with many `*`s (`*a*a*a*a*b`) can keep a backtracking
 * engine busy for exponential time on a long value, and a filter can arrive in a shared URL.
 * This greedy matcher's work is bounded by the product of the two lengths, and nothing in a
 * pattern needs escaping.
 */
export const wildcardMatch = (pattern: string, text: string): boolean => {
  const p = Array.from(pattern.toLowerCase());
  const t = Array.from(text.toLowerCase());
  let pi = 0;
  let ti = 0;
  let star = -1;
  let resume = 0;
  while (ti < t.length) {
    if (pi < p.length && p[pi] !== '*' && (p[pi] === '?' || p[pi] === t[ti])) {
      pi += 1;
      ti += 1;
    } else if (pi < p.length && p[pi] === '*') {
      star = pi;
      pi += 1;
      resume = ti;
    } else if (star >= 0) {
      // Let the last `*` take one more character, and try again from there.
      pi = star + 1;
      resume += 1;
      ti = resume;
    } else {
      return false;
    }
  }
  while (pi < p.length && p[pi] === '*') pi += 1;
  return pi === p.length;
};

/** `=` on text: a wildcard pattern matches the whole value; otherwise the value is equal. */
export const textEquals = (itemValue: unknown, tokenValue: unknown): boolean => {
  const pattern = asText(tokenValue);
  const value = asText(itemValue);
  return hasWildcards(pattern) ? wildcardMatch(pattern, value) : value === pattern;
};

/** `:` on text: a wildcard pattern matches part of the value; otherwise a case-insensitive substring. */
export const textContains = (itemValue: unknown, tokenValue: unknown): boolean => {
  const pattern = asText(tokenValue);
  const value = asText(itemValue);
  return hasWildcards(pattern) ? wildcardMatch(`*${pattern}*`, value) : value.toLowerCase().includes(pattern.toLowerCase());
};

const TEXT_MATCH: Record<string, (itemValue: unknown, tokenValue: unknown) => boolean> = {
  '=': textEquals,
  '!=': (itemValue, tokenValue) => !textEquals(itemValue, tokenValue),
  ':': textContains,
  '!:': (itemValue, tokenValue) => !textContains(itemValue, tokenValue),
};

// ---------------------------------------------------------------------------
// Numbers and dates: a missing or unreadable value matches no comparison
// ---------------------------------------------------------------------------

const compare = (operator: PropertyFilterOperator, a: number | string, b: number | string): boolean => {
  switch (operator) {
    case '=':
      return a === b;
    case '!=':
      return a !== b;
    case '<':
      return a < b;
    case '<=':
      return a <= b;
    case '>':
      return a > b;
    case '>=':
      return a >= b;
    default:
      return false;
  }
};

const asNumber = (value: unknown): number | null => {
  if (value === null || value === undefined || (typeof value === 'string' && value.trim() === '')) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
};

/** A numeric comparison of a row's value with the token's. */
export const numberMatch =
  (operator: PropertyFilterOperator) =>
  (itemValue: unknown, tokenValue: unknown): boolean => {
    const a = asNumber(itemValue);
    const b = asNumber(tokenValue);
    return a !== null && b !== null && compare(operator, a, b);
  };

const DAY = /^(\d{4})[-/](\d{2})[-/](\d{2})$/;

/** A filter's date (`YYYY-MM-DD`, or the date input's `YYYY/MM/DD`) as `YYYY-MM-DD`, or null. */
export const filterDay = (value: unknown): string | null => {
  const match = typeof value === 'string' ? DAY.exec(value.trim()) : null;
  return match ? `${match[1]}-${match[2]}-${match[3]}` : null;
};

/** The calendar day, in the browser's time zone (the one the table shows times in), of an ISO timestamp. */
export const localDay = (value: unknown): string | null => {
  if (typeof value !== 'string' || !value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
};

/** A comparison of the day a run was created or completed with the token's day. */
export const dateMatch =
  (operator: PropertyFilterOperator) =>
  (itemValue: unknown, tokenValue: unknown): boolean => {
    const a = localDay(itemValue);
    const b = filterDay(tokenValue);
    return a !== null && b !== null && compare(operator, a, b);
  };

// ---------------------------------------------------------------------------
// The Cloudscape filtering properties
// ---------------------------------------------------------------------------

export interface RunFilterLabels {
  /** The column header of each field, which is also its property label. */
  properties: Record<RunFilterKey, string>;
  /** The heading over a field's suggested values. */
  valuesOf: (propertyLabel: string) => string;
}

/**
 * The PropertyFilter properties for the run list. Every operator carries its own `match`, so
 * `useCollection` applies these rules, wildcards included, to property tokens and to free text.
 */
export const runFilteringProperties = (labels: RunFilterLabels, dateForm: PropertyFilterOperatorForm<string>): PropertyFilterProperty[] =>
  (Object.keys(RUN_FILTER_FIELDS) as RunFilterKey[]).map((key) => {
    const kind = RUN_FILTER_FIELDS[key];
    const propertyLabel = labels.properties[key];
    const operators: PropertyFilterOperatorExtended<string>[] = OPERATORS[kind].map((operator) => {
      if (kind === 'text') return { operator, match: TEXT_MATCH[operator] };
      if (kind === 'number') return { operator, match: numberMatch(operator) };
      return { operator, match: dateMatch(operator), form: dateForm };
    });
    return { key, propertyLabel, groupValuesLabel: labels.valuesOf(propertyLabel), operators };
  });

/** How a suggested value reads, when it is not the value itself (a run status in the UI's language). */
export type RunFilterValueLabels = Partial<Record<(typeof SUGGESTED_RUN_FILTER_KEYS)[number], (value: string) => string>>;

/**
 * The distinct values of the suggested fields across the loaded runs. A field in `labels`
 * shows each value through it, and the filter still matches the value itself.
 *
 * Each field's values are in the order the user reads them: by the text shown (the label
 * where there is one), collated for `locale`, the UI's language. Ordering by the stored value
 * would list French statuses in the order of their English codes.
 */
export const runFilteringOptions = (
  runs: readonly Record<string, unknown>[],
  labels: RunFilterValueLabels = {},
  locale?: string,
): { propertyKey: string; value: string; label?: string }[] => {
  const collator = new Intl.Collator(locale);
  return SUGGESTED_RUN_FILTER_KEYS.flatMap((propertyKey) => {
    const labelOf = labels[propertyKey];
    return [...new Set(runs.map((run) => asText(run[propertyKey])).filter((value) => value !== ''))]
      .map((value) => ({ value, shown: labelOf ? labelOf(value) : value }))
      .sort((a, b) => collator.compare(a.shown, b.shown) || collator.compare(a.value, b.value))
      .map(({ value, shown }) => (labelOf ? { propertyKey, value, label: shown } : { propertyKey, value }));
  });
};

// ---------------------------------------------------------------------------
// The filter in the URL
// ---------------------------------------------------------------------------

/** The URL query parameter that holds the list's filter. */
export const RUN_FILTER_PARAM = 'filter';

export const EMPTY_RUN_FILTER: PropertyFilterQuery = { operation: 'and', tokens: [], tokenGroups: [] };

type Entry = PropertyFilterToken | PropertyFilterTokenGroup;

const isGroup = (entry: Entry): entry is PropertyFilterTokenGroup => 'operation' in entry && 'tokens' in entry;

/** The filter's entries: its token groups, or its tokens when it has none (a query without groups). */
const entriesOf = (query: PropertyFilterQuery): readonly Entry[] => query.tokenGroups ?? query.tokens;

const plainToken = ({ propertyKey, operator, value }: PropertyFilterToken): PropertyFilterToken =>
  propertyKey ? { propertyKey, operator, value } : { operator, value };

/** The filter as the URL holds it, or '' for no filter. */
export const serializeRunFilter = (query: PropertyFilterQuery): string => {
  const entries = entriesOf(query);
  if (!entries.length) return '';
  return JSON.stringify({
    operation: query.operation,
    tokenGroups: entries.map((entry) =>
      isGroup(entry)
        ? { operation: entry.operation, tokens: entry.tokens.map((token) => plainToken(token as PropertyFilterToken)) }
        : plainToken(entry),
    ),
  });
};

// Bounds on what a URL may ask for, well above what anyone types. The tokens are counted
// across every group, not per group: each one is matched against every loaded run, so a cap
// per level would let a link carry its square (2,500 tokens against 5,000 runs).
export const MAX_FILTER_TOKENS = 50;
const MAX_VALUE_LENGTH = 500;

const isOperation = (value: unknown): value is 'and' | 'or' => value === 'and' || value === 'or';

const validToken = (raw: unknown): PropertyFilterToken | null => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const { propertyKey, operator, value } = raw as Record<string, unknown>;
  if (typeof operator !== 'string') return null;
  const text = typeof value === 'string' && value.length <= MAX_VALUE_LENGTH;
  if (propertyKey === undefined) return text && FREE_TEXT_OPERATORS.includes(operator) ? { operator, value } : null;
  if (typeof propertyKey !== 'string' || !Object.hasOwn(RUN_FILTER_FIELDS, propertyKey)) return null;
  const kind = RUN_FILTER_FIELDS[propertyKey as RunFilterKey];
  if (!OPERATORS[kind].includes(operator)) return null;
  // The date form leaves the value null when it is applied with no date picked; that token
  // matches nothing, before a reload and after it.
  if (kind === 'date') return value === null || filterDay(value) !== null ? { propertyKey, operator, value } : null;
  return text ? { propertyKey, operator, value } : null;
};

/**
 * The filter a URL holds, or null when it holds none or one that is malformed in any part: an
 * unknown field or operator, a value of the wrong shape, nesting deeper than a group, more than
 * `MAX_FILTER_TOKENS` tokens in all. A shared link is either applied as written or not at all.
 */
export const parseRunFilter = (raw: string | null): PropertyFilterQuery | null => {
  if (!raw) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const { operation, tokenGroups } = parsed as Record<string, unknown>;
  if (!isOperation(operation) || !Array.isArray(tokenGroups) || !tokenGroups.length || tokenGroups.length > MAX_FILTER_TOKENS) return null;
  const entries: Entry[] = [];
  let tokenCount = 0;
  for (const entry of tokenGroups) {
    if (entry && typeof entry === 'object' && 'tokens' in entry) {
      const group = entry as Record<string, unknown>;
      if (!isOperation(group.operation) || !Array.isArray(group.tokens) || !group.tokens.length) return null;
      tokenCount += group.tokens.length;
      if (tokenCount > MAX_FILTER_TOKENS) return null;
      const tokens = group.tokens.map(validToken);
      if (tokens.some((token) => token === null)) return null;
      entries.push({ operation: group.operation, tokens: tokens as PropertyFilterToken[] });
    } else {
      tokenCount += 1;
      if (tokenCount > MAX_FILTER_TOKENS) return null;
      const token = validToken(entry);
      if (!token) return null;
      entries.push(token);
    }
  }
  return { operation, tokens: [], tokenGroups: entries };
};
