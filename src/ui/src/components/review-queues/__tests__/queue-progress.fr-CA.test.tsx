// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Queue Progress panel's line in French (Canada), with the committed catalog. A Test Studio queue counts its
 * completed documents: the count stands alone and the noun agrees with the total, so no count reads with a plural
 * the total chose (« 0 sur 2 000 documents terminés », never « 0 documents sur 2 000 terminés »).
 */

import React from 'react';
import { render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import QueueProgress from '../QueueProgress';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

/** The line under the bar, with the locale's no-break spaces made plain so the expectations read as text. */
const lineFor = (count: number, total: number): string => {
  const { unmount } = render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
      <QueueProgress count={count} total={total} countLabel="completed" description="d" />
    </IntlProvider>,
  );
  const text = createWrapper(document.body).findProgressBar()!.findAdditionalInfo()!.getElement().textContent ?? '';
  unmount();
  return text.replace(/[\u00a0\u202f]/g, ' ');
};

describe('Queue Progress in French (Canada)', () => {
  it.each([
    [0, 2000, '0 sur 2 000 documents terminés'],
    [1, 2, '1 sur 2 documents terminés'],
    [2, 2, '2 sur 2 documents terminés'],
    [0, 1, '0 sur 1 document terminé'],
    [1, 1, '1 sur 1 document terminé'],
  ])('reads %i of %i completed with nothing that disagrees with the count', (count, total, line) => {
    expect(lineFor(count, total)).toBe(line);
  });
});
