// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable react/no-array-index-key */

import React from 'react';
import {
  colorBackgroundStatusError,
  colorBackgroundStatusSuccess,
  colorTextStatusError,
  colorTextStatusSuccess,
} from '@cloudscape-design/design-tokens';
import { Table, Box, SpaceBetween, Badge, Header, ButtonDropdown, type TableProps } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import useElementWidth from '../../hooks/use-element-width';
import { useDebounce } from '../../hooks/useDebounce';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { compareByShownText } from '../../i18n/collate';

interface ConfigurationComparisonProps {
  versions: string[];
  configs: Record<string, unknown>;
}

const messages = defineMessages<{
  invalidTitle: NoMessageValues;
  invalidBody: NoMessageValues;
  missing: NoMessageValues;
  notSet: NoMessageValues;
  columnField: NoMessageValues;
  noDifferences: NoMessageValues;
  identical: NoMessageValues;
  exportCsv: NoMessageValues;
  exportJson: NoMessageValues;
  export: NoMessageValues;
  header: { readonly versions: string };
}>({
  invalidTitle: {
    id: 'configuration.comparison.invalidTitle',
    defaultMessage: 'Invalid comparison data',
    description: 'Configuration comparison: title shown when the configurations to compare are missing.',
  },
  invalidBody: {
    id: 'configuration.comparison.invalidBody',
    defaultMessage: 'Unable to compare configurations due to missing data.',
    description: 'Configuration comparison: text under "Invalid comparison data".',
  },
  missing: {
    id: 'configuration.comparison.missing',
    defaultMessage: 'Missing',
    description:
      'Configuration comparison: badge in a cell when the setting is absent from that profile or revision (le paramètre, masculine).',
  },
  notSet: {
    id: 'configuration.comparison.notSet',
    defaultMessage: 'Not set',
    description: 'Configuration comparison: badge in a cell when the setting has no value in that profile (le paramètre, masculine).',
  },
  columnField: {
    id: 'configuration.comparison.columnField',
    defaultMessage: 'Field',
    description:
      'Configuration comparison table: column header for the path of the setting that differs. The other columns are profile or revision names.',
  },
  noDifferences: {
    id: 'configuration.comparison.noDifferences',
    defaultMessage: 'No differences found',
    description: 'Configuration comparison: shown when the compared configurations are identical.',
  },
  identical: {
    id: 'configuration.comparison.identical',
    defaultMessage: 'The selected configuration profiles are identical.',
    description: 'Configuration comparison: text under "No differences found".',
  },
  exportCsv: {
    id: 'configuration.comparison.exportCsv',
    defaultMessage: 'Export as CSV',
    description: 'Configuration comparison: item of the Export menu that downloads the differences as a CSV file.',
  },
  exportJson: {
    id: 'configuration.comparison.exportJson',
    defaultMessage: 'Export as JSON',
    description: 'Configuration comparison: item of the Export menu that downloads the differences as a JSON file.',
  },
  export: {
    id: 'configuration.comparison.export',
    defaultMessage: 'Export',
    description: 'Configuration comparison: menu button that downloads the differences.',
  },
  header: {
    id: 'configuration.comparison.header',
    defaultMessage: 'Config differences between versions: [{versions}]',
    description:
      'Configuration comparison: heading of the table of differences. {versions} is the comma-separated list of the profile or revision names compared.',
  },
});

// --- Word-level diff (used when exactly two versions are compared) -----------
// Tokenize keeping whitespace so re-joined output is faithful to the original.
const tokenize = (s: string): string[] => s.match(/\s+|\S+/g) ?? [];

type DiffToken = { value: string; type: 'common' | 'removed' | 'added' };

// Longest-common-subsequence word diff. Skipped for very large inputs to avoid
// the O(n*m) table blowing up (falls back to plain full-text rendering).
const MAX_DIFF_TOKENS = 4000;

// Record keys of a stored profile that are not configuration settings, so never compared.
const IGNORED_FIELDS = new Set(['UpdatedAt', 'Description', 'CreatedAt', 'IsActive', 'Configuration', 'version_name']);

// Internal marker for a setting absent from one side; shown as the Missing badge, never as text.
const MISSING = '<missing>';
const diffTokens = (a: string, b: string): DiffToken[] | null => {
  const at = tokenize(a);
  const bt = tokenize(b);
  if (at.length > MAX_DIFF_TOKENS || bt.length > MAX_DIFF_TOKENS) return null;

  const n = at.length;
  const m = bt.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i][j] = at[i] === bt[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const out: DiffToken[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (at[i] === bt[j]) {
      out.push({ value: at[i], type: 'common' });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      out.push({ value: at[i], type: 'removed' });
      i += 1;
    } else {
      out.push({ value: bt[j], type: 'added' });
      j += 1;
    }
  }
  while (i < n) {
    out.push({ value: at[i], type: 'removed' });
    i += 1;
  }
  while (j < m) {
    out.push({ value: bt[j], type: 'added' });
    j += 1;
  }
  return out;
};

// Render one side of a two-version diff: `side='left'` shows common + removed
// tokens (what the first version has), `side='right'` shows common + added.
const renderDiffSide = (tokens: DiffToken[], side: 'left' | 'right'): React.ReactNode => {
  const dropType = side === 'left' ? 'added' : 'removed';
  const markType = side === 'left' ? 'removed' : 'added';
  const markStyle: React.CSSProperties =
    side === 'left'
      ? { backgroundColor: colorBackgroundStatusError, textDecoration: 'line-through', color: colorTextStatusError }
      : { backgroundColor: colorBackgroundStatusSuccess, color: colorTextStatusSuccess };
  return (
    <Box>
      <span style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'monospace', fontSize: '12px' }}>
        {tokens
          .filter((t) => t.type !== dropType)

          .map((t, idx) =>
            t.type === markType ? (
              <mark key={idx} style={markStyle}>
                {t.value}
              </mark>
            ) : (
              <span key={idx}>{t.value}</span>
            ),
          )}
      </span>
    </Box>
  );
};

// Scrollable, wrapping container for full-length text/JSON values (no truncation).
const scrollBoxStyle: React.CSSProperties = {
  whiteSpace: 'pre-wrap',
  wordBreak: 'break-word',
  fontFamily: 'monospace',
  fontSize: '12px',
  maxHeight: '240px',
  overflow: 'auto',
  display: 'block',
};

// Column sizing. Cloudscape's resizable columns take PIXEL widths; percentage strings
// are not supported there and make a dragged column swallow its neighbours. So the
// columns are fitted to the measured width, and re-fitted when the dialog or the
// window is resized (debounced, because re-fitting remounts the table).
const FIELD_COLUMN_MIN = 160;
const FIELD_COLUMN_MAX = 420;
const VALUE_COLUMN_MIN = 160;
// Table border and cell padding inside the measured wrapper.
const TABLE_CHROME = 40;
const REFIT_DELAY_MS = 200;

/** One configuration path whose value differs between the versions compared. */
interface Difference {
  field: string;
  values: Record<string, string>;
}

/**
 * The differences table, sorted in the browser by the column the user clicks. `remountKey`
 * remounts the inner table, not this component, so a new column fit keeps the sort.
 */
const DifferencesTable = ({ items, remountKey, ...props }: TableProps<Difference> & { remountKey: string }): React.JSX.Element => {
  const { items: sorted, collectionProps } = useLocaleCollection(items, { sorting: {} });
  return <Table key={remountKey} {...props} {...collectionProps} items={sorted} />;
};

export const fitColumnWidths = (available: number, valueColumns: number): { field: number; value: number } | null => {
  if (available <= 0 || valueColumns <= 0) return null;
  const usable = Math.max(available - TABLE_CHROME, 0);
  const field = Math.min(FIELD_COLUMN_MAX, Math.max(FIELD_COLUMN_MIN, Math.round(usable * 0.28)));
  const value = Math.max(VALUE_COLUMN_MIN, Math.floor((usable - field) / valueColumns));
  return { field, value };
};

const ConfigurationComparison = ({ versions, configs }: ConfigurationComparisonProps): React.JSX.Element => {
  const intl = useIntl();
  const [measureRef, measuredWidth] = useElementWidth<HTMLDivElement>();
  const fitWidth = useDebounce(measuredWidth, REFIT_DELAY_MS);

  // Safety checks
  if (!versions || !Array.isArray(versions) || !configs) {
    return (
      <Box textAlign="center" color="inherit">
        <SpaceBetween size="m">
          <b>
            <FormattedMessage {...messages.invalidTitle} />
          </b>
          <Box variant="p">
            <FormattedMessage {...messages.invalidBody} />
          </Box>
        </SpaceBetween>
      </Box>
    );
  }

  // Find differences between configurations with deep diff support for classes and rules
  const findDifferences = (configsToCompare: Record<string, unknown>) => {
    const differences: Difference[] = [];
    const ignoredFields = IGNORED_FIELDS;

    // Check if an array contains identity-keyed objects (e.g., classes, rule_classes with $id fields)
    const isIdentityKeyedArray = (arr: unknown): boolean => {
      return Array.isArray(arr) && arr.length > 0 && arr.every((item) => typeof item === 'object' && item !== null && '$id' in item);
    };

    // Recursively extract all leaf paths from a value, using $id-based keys for identity arrays
    const getPathsFromValue = (value: unknown, currentPath: string): string[] => {
      const paths: string[] = [];

      if (Array.isArray(value)) {
        if (isIdentityKeyedArray(value)) {
          // Identity-keyed array (classes, rule_classes): use $id as key segment
          for (const item of value) {
            const itemPrefix = `${currentPath}[${item['$id']}]`;
            for (const [propKey, propValue] of Object.entries(item)) {
              if (propKey === '$id') continue; // Skip the identity key itself
              getPathsFromValue(propValue, `${itemPrefix}.${propKey}`).forEach((p) => paths.push(p));
            }
          }
        } else {
          // Regular array: treat as leaf value (will be stringified for comparison)
          paths.push(currentPath);
        }
      } else if (typeof value === 'object' && value !== null) {
        for (const [key, val] of Object.entries(value)) {
          if (ignoredFields.has(key)) continue;
          const childPath = currentPath ? `${currentPath}.${key}` : key;
          getPathsFromValue(val, childPath).forEach((p) => paths.push(p));
        }
      } else {
        paths.push(currentPath);
      }

      return paths;
    };

    // Get nested value using dot notation path with identity-keyed array bracket support
    // Supports paths like: "classes[Payslip].description" or "rule_classes[global_periods].rule_properties.field"
    const getNestedValue = (dictionary: Record<string, unknown>, path: string): unknown => {
      const parts = path.split('.');
      let current: Record<string, unknown> | null = dictionary;

      for (const part of parts) {
        if (current === null || current === undefined) return null;

        // Check for identity bracket notation: fieldName[id]
        const bracketMatch = part.match(/^(.+?)\[(.+)\]$/);
        if (bracketMatch) {
          const arrayKey = bracketMatch[1];
          const id = bracketMatch[2];
          const arr = current[arrayKey];
          if (!Array.isArray(arr)) return null;
          current = (arr.find((item) => item && item['$id'] === id) || null) as Record<string, unknown> | null;
        } else if (typeof current === 'object' && current !== null && part in current) {
          // nosemgrep: javascript.lang.security.audit.prototype-pollution.prototype-pollution-loop
          current = current[part] as Record<string, unknown> | null;
        } else {
          return null;
        }
      }
      return current;
    };

    // Get all possible paths from all configs
    const allPaths = new Set<string>();
    Object.values(configsToCompare).forEach((config) => {
      getPathsFromValue(config || {}, '').forEach((path) => {
        if (path) allPaths.add(path);
      });
    });

    // Sort paths for consistent ordering
    const sortedPaths = Array.from(allPaths).sort();

    // Stringify a value for comparison (handles arrays, objects, primitives)
    const stringifyValue = (value: unknown): string => {
      if (value === null || value === undefined) return MISSING;
      if (typeof value === 'string') return value.trim();
      if (typeof value === 'object') return JSON.stringify(value);
      return String(value).trim();
    };

    // Numeric-aware comparison: treats "5" and "5.0" as equal
    const isNumeric = (v: unknown): boolean => {
      if (v === MISSING) return false;
      if (typeof v === 'number') return true;
      if (typeof v === 'string' && v.trim() !== '') return !Number.isNaN(Number(v));
      return false;
    };
    const areStrValuesEqual = (a: string, b: string): boolean => {
      if (a === b) return true;
      if (isNumeric(a) && isNumeric(b)) return Number(a) === Number(b);
      return false;
    };

    // Check each path for differences
    sortedPaths.forEach((path) => {
      const values: Record<string, string> = {};
      let hasDifferences = false;
      let firstValue: string | null = null;
      let firstValueSet = false;

      versions.forEach((version) => {
        const config = configsToCompare[version];
        const value = getNestedValue((config || {}) as Record<string, unknown>, path);
        const strValue = stringifyValue(value);

        values[version] = strValue;

        // Check for differences using numeric-aware comparison
        if (!firstValueSet) {
          firstValue = strValue;
          firstValueSet = true;
        } else if (!areStrValuesEqual(firstValue ?? '', strValue)) {
          hasDifferences = true;
        }
      });

      // Include if there are differences (including missing vs present)
      if (hasDifferences) {
        differences.push({
          field: path,
          values,
        });
      }
    });

    return differences.sort(compareByShownText((d: Difference) => d.field, intl.locale));
  };

  // Pretty-print a stored comparison string: if it's JSON, expand it with
  // indentation; otherwise return as-is. Keeps full content (no truncation).
  const prettify = (value: string): string => {
    if ((value.startsWith('{') && value.endsWith('}')) || (value.startsWith('[') && value.endsWith(']'))) {
      try {
        return JSON.stringify(JSON.parse(value), null, 2);
      } catch {
        // not valid JSON — fall through
      }
    }
    return value;
  };

  // Format a single value for display (used for 3+ version comparisons, where a
  // pairwise diff doesn't apply). Shows the full value in a scrollable box.
  const formatValue = (value: unknown): React.ReactNode => {
    if (value === MISSING)
      return (
        <Badge color="grey">
          <FormattedMessage {...messages.missing} />
        </Badge>
      );
    if (value === undefined)
      return (
        <Badge color="grey">
          <FormattedMessage {...messages.notSet} />
        </Badge>
      );
    if (value === null) return <Badge color="grey">null</Badge>;
    if (typeof value === 'boolean') return value ? 'true' : 'false';
    const text = prettify(String(value));
    return <span style={scrollBoxStyle}>{text}</span>;
  };

  // Whether a stored value is "present" (renders as an absence badge otherwise).
  const isAbsent = (value: string): boolean => value === MISSING;

  // Render a diff cell for the two-version case. `side` picks which version's
  // perspective this column shows.
  const renderDiffCell = (item: { field: string; values: Record<string, string> }, side: 'left' | 'right'): React.ReactNode => {
    const [va, vb] = versions;
    const aVal = item.values[va];
    const bVal = item.values[vb];
    const own = side === 'left' ? aVal : bVal;
    if (isAbsent(own))
      return (
        <Badge color="grey">
          <FormattedMessage {...messages.missing} />
        </Badge>
      );
    // If either side is missing, there's nothing to diff against — show full value.
    if (isAbsent(aVal) || isAbsent(bVal)) return <span style={scrollBoxStyle}>{prettify(own)}</span>;
    const tokens = diffTokens(prettify(aVal), prettify(bVal));
    if (!tokens) return <span style={scrollBoxStyle}>{prettify(own)}</span>;
    return <Box>{renderDiffSide(tokens, side)}</Box>;
  };

  // Now configs are already merged, no need to parse old format
  const differences = findDifferences(configs);

  // Export functions
  const exportToCSV = () => {
    // The CSV file stays English by design (column header and 'Not set'), like every export.
    const headers = ['Field', ...versions];
    const rows = differences.map((diff) => [diff.field, ...versions.map((version) => diff.values[version] || 'Not set')]);

    const csvContent = [headers, ...rows].map((row) => row.map((cell) => `"${cell}"`).join(',')).join('\n');

    const blob = new Blob([csvContent], { type: 'text/csv' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `config-differences-${versions.join('-')}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const exportToJSON = () => {
    const exportData = {
      versions,
      differences: differences.map((diff) => ({
        field: diff.field,
        values: diff.values,
      })),
    };

    const jsonContent = JSON.stringify(exportData, null, 2);
    const blob = new Blob([jsonContent], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `config-differences-${versions.join('-')}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const widths = fitColumnWidths(fitWidth, versions.length);

  // Two-version comparisons get a word-level diff (added=green, removed=red);
  // 3+ versions fall back to showing each full value side by side.
  const isPairwiseDiff = versions.length === 2;

  const columnDefinitions = [
    {
      id: 'field',
      header: intl.formatMessage(messages.columnField),
      // Config paths are long and dotted, with no natural break points.
      cell: (item: Difference) => <span style={{ overflowWrap: 'anywhere' }}>{item.field}</span>,
      sortingField: 'field',
      width: widths?.field,
      minWidth: 140,
    },
    ...versions.map((version, index) => ({
      id: version,
      header: version,
      cell: (item: Difference) =>
        isPairwiseDiff ? renderDiffCell(item, index === 0 ? 'left' : 'right') : formatValue(item.values[version]),
      width: widths?.value,
      minWidth: 160,
    })),
  ];

  return (
    <div ref={measureRef}>
      <SpaceBetween size="m">
        {differences.length === 0 ? (
          <Box textAlign="center" color="inherit">
            <SpaceBetween size="m">
              <b>
                <FormattedMessage {...messages.noDifferences} />
              </b>
              <Box variant="p">
                <FormattedMessage {...messages.identical} />
              </Box>
            </SpaceBetween>
          </Box>
        ) : (
          <DifferencesTable
            // Remount on a new fit so the fitted widths apply (Cloudscape reads column
            // widths when the table mounts).
            remountKey={widths ? `${widths.field}-${widths.value}` : 'unmeasured'}
            resizableColumns
            wrapLines={true}
            columnDefinitions={columnDefinitions}
            items={differences}
            header={
              <Header
                actions={
                  <ButtonDropdown
                    items={[
                      { text: intl.formatMessage(messages.exportCsv), id: 'csv' },
                      { text: intl.formatMessage(messages.exportJson), id: 'json' },
                    ]}
                    onItemClick={({ detail }) => {
                      if (detail.id === 'csv') exportToCSV();
                      if (detail.id === 'json') exportToJSON();
                    }}
                  >
                    <FormattedMessage {...messages.export} />
                  </ButtonDropdown>
                }
              >
                <FormattedMessage {...messages.header} values={{ versions: versions.join(', ') }} />
              </Header>
            }
            empty={
              <Box textAlign="center" color="inherit">
                <FormattedMessage {...messages.noDifferences} />
              </Box>
            }
          />
        )}
      </SpaceBetween>
    </div>
  );
};

export default ConfigurationComparison;
