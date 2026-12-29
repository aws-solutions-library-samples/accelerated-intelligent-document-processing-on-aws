// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { formatFixed } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';

/**
 * A score range's label on the results page's chart, its tooltip and the dialog a bar opens. The range's key holds
 * its two bounds with English decimals ('0.3-0.4'), and stays the key; the label writes each bound with the UI's
 * decimals, as the page writes the scores beside it: « 0,3-0,4 » in French, "0.3-0.4" in English as before.
 */
export const scoreRangeLabel = (key: string, locale: Locale): string =>
  key
    ? key
        .split('-')
        .map((bound) => formatFixed(Number(bound), locale, 1))
        .join('-')
    : '';
