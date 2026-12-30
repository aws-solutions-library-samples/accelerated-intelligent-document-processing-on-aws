// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Money formatting for the run cost breakdown.
 *
 * The table used to interpolate raw numbers (`` `$${details.unit_cost}` ``), which
 * hands the reader whatever JavaScript's default number-to-string produces. On a
 * live run that meant two unreadable forms in the same column:
 *
 * - `$2.39999999999999996` — binary floating point noise, from a price that is
 *   exactly $2.40.
 * - `$2.4e-7` and `$6e-8` — exponent notation, which JS switches to below 1e-6.
 *   Nobody reads a bill in scientific notation.
 *
 * And `toFixed(4)` is not the fix on its own: applied to a per-unit price of
 * 2.4e-7 it renders `$0.0000`, which reads as free.
 *
 * So there are two formatters here, because the two columns have genuinely
 * different jobs. Estimated cost is a money column — aligned, fixed places.
 * Unit cost spans eight orders of magnitude in one table (dollars per 1M tokens
 * next to dollars per page), so it needs adaptive precision.
 *
 * Both formatters decide the precision and delegate the rendering to
 * `formatUsDollars`, which prints `US$` in every locale with the locale's own
 * digits and separators (`US$0.0123` in English, `0,0123 US$` in French). The
 * locale is a required parameter so that no caller formats in `en` by accident.
 * The words a cell shows instead of an amount (N/A, Not priced) are messages, in
 * the UI's language through the caller's `intl`.
 */

import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';
import { formatUsDollars } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';

const messages = defineMessages<{ notAvailable: NoMessageValues; notPriced: NoMessageValues }>({
  notAvailable: {
    id: 'testStudio.formatCost.notAvailable',
    defaultMessage: 'N/A',
    description:
      "Shown in the Unit Cost or Estimated Cost column of a Test Studio run's cost breakdown instead of an amount: the amount is not a number, or a priced service has no cost for this run. Not applicable; keep it as short.",
  },
  notPriced: {
    id: 'testStudio.formatCost.notPriced',
    defaultMessage: 'Not priced',
    description:
      "Shown in both the Unit Cost and the Estimated Cost columns of a Test Studio run's cost breakdown for a service the pricing configuration does not cover, so its cost is unknown. Short.",
  },
});

/** N/A in the caller's language; the English one when no `intl` is given. */
const notAvailable = (intl?: IntlShape): string =>
  intl ? intl.formatMessage(messages.notAvailable) : String(messages.notAvailable.defaultMessage);

/** Decimal places in the money column, and the floor below which it would read as US$0.0000. */
const MONEY_PLACES = 4;

/** Significant digits kept for a value too small for the money column's fixed places. */
const SMALL_VALUE_SIGNIFICANT_DIGITS = 2;

/**
 * Decimal places needed to show `digits` significant digits of a sub-1 value,
 * capped at the 100 fraction digits `Intl` accepts.
 */
const placesForSmallValue = (abs: number, digits: number): number => Math.min(100, Math.ceil(-Math.log10(abs)) + digits);

/**
 * A dollar amount for the Estimated Cost column: fixed places so the column
 * aligns, extended only when the value would otherwise round away to nothing.
 */
export const formatCostUsd = (value: number, locale: Locale, intl: IntlShape): string => {
  if (!Number.isFinite(value)) return notAvailable(intl);
  if (value === 0) return formatUsDollars(0, locale, { fractionDigits: MONEY_PLACES });

  const abs = Math.abs(value);
  if (abs >= 10 ** -MONEY_PLACES) return formatUsDollars(value, locale, { fractionDigits: MONEY_PLACES });

  // Too small for four places. Showing a couple of significant digits is honest;
  // US$0.0000 is not. Trailing zeros are dropped here and not above, because these
  // rows fall outside the fixed-place alignment anyway — a padded 'US$0.000000240'
  // buys nothing.
  return formatUsDollars(value, locale, {
    fractionDigits: { minimum: 0, maximum: placesForSmallValue(abs, SMALL_VALUE_SIGNIFICANT_DIGITS) },
  });
};

/**
 * A per-unit price: as many places as the value needs and no more, so $2.40 does
 * not arrive as `$2.39999999999999996` and $0.00000024 does not arrive as
 * `$2.4e-7`.
 *
 * `intl` words a value that is not a number. Without it that stays the English N/A:
 * the document panel's metering table calls this without one, and only ever with a
 * finite price (`priceMetering` turns any other price into "unpriced").
 */
export const formatUnitCostUsd = (value: number, locale: Locale, intl?: IntlShape): string => {
  if (!Number.isFinite(value)) return notAvailable(intl);
  if (value === 0) return formatUsDollars(0, locale, { fractionDigits: 0 });

  const abs = Math.abs(value);
  // Round away binary noise at `places`; the zeros the rounding would pad are dropped.
  const places = abs >= 0.01 ? MONEY_PLACES : placesForSmallValue(abs, 3);
  return formatUsDollars(value, locale, { fractionDigits: { minimum: 0, maximum: places } });
};

/**
 * The two cost cells for one metering row, from the row's unit price and its
 * estimated cost.
 *
 * There are three states here and they must not be collapsed to two:
 *
 *  - `unitCost === null` => genuinely UNPRICED. Nothing in the pricing table
 *    covers this service, so this row's cost is unknown and the run total is an
 *    understatement. Labelled 'Not priced' in BOTH columns.
 *  - `unitCost === 0` with `cost === 0` => metered but NOT CHARGEABLE. Rows like
 *    `totalTokens` and `requests` are counts; nothing is billed. Labelled '—'.
 *  - `unitCost > 0` => a real charge, formatted as money.
 *
 * The null test has to come FIRST. A null `unit_cost` implies a null
 * `estimated_cost`, which the caller's `|| 0` turns into 0, so a single
 * `cost === 0 && (unitCost === null || unitCost === 0)` test swallowed the
 * unpriced case into the not-chargeable one: 'Not priced' was unreachable and an
 * unpriced service read as free — the exact reading GitHub issue #926 set out to
 * eliminate. This lives here rather than inline in the table's JSX so that
 * ordering is directly testable.
 */
export const costCellLabels = (
  unitCost: number | null,
  cost: number,
  locale: Locale,
  intl: IntlShape,
): { unitCost: string; estimatedCost: string } => {
  if (unitCost === null) {
    const notPriced = intl.formatMessage(messages.notPriced);
    return { unitCost: notPriced, estimatedCost: notPriced };
  }
  if (unitCost === 0 && cost === 0) return { unitCost: '—', estimatedCost: '—' };
  return {
    unitCost: formatUnitCostUsd(unitCost, locale, intl),
    estimatedCost: cost > 0 ? formatCostUsd(cost, locale, intl) : notAvailable(intl),
  };
};

/** Parse a value that may arrive from the API as either a number or a numeric string. */
export const asFiniteNumber = (value: unknown): number | null => {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string') {
    const parsed = Number.parseFloat(value.replace(/[$,]/g, ''));
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
};
