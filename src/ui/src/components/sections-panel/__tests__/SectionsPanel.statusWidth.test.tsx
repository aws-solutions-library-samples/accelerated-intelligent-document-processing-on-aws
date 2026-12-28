// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Document Sections table's Status column is never narrower than its status (#3062).
 *
 * The data columns share the table's width evenly, and with six of them on a narrow
 * page the status "Degraded" broke mid-word. The Status column declares a least width
 * and the even share keeps it; the other columns keep none, as before.
 */

import { describe, expect, it } from 'vitest';

import { fillTableColumns } from '../../common/detail-table-columns';
import { EMPTY_CLASSIFICATION_INDEX } from '../../common/classification-comparison-utils';
import { SECTION_STATUS_MIN_WIDTH, sectionColumnDefinitions } from '../SectionsPanel';

describe('Document Sections Status column width', () => {
  const columns = sectionColumnDefinitions(undefined, {}, EMPTY_CLASSIFICATION_INDEX);
  const visible = columns.map((c) => c.id as string);
  const filled = fillTableColumns(columns, visible);

  it('keeps its least width through the even share of the data columns', () => {
    const status = filled.find((c) => c.id === 'status');
    expect(status?.minWidth).toBe(SECTION_STATUS_MIN_WIDTH);
    expect(status?.width).toMatch(/^calc\(/);
  });

  it('leaves the other data columns without one', () => {
    for (const column of filled.filter((c) => c.id !== 'status' && c.id !== 'actions')) {
      expect(column.minWidth, String(column.id)).toBeUndefined();
    }
  });
});
