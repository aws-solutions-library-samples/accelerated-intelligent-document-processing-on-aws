// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A refused page token on the set detail table restarts the list, not an error.
 *
 * `getTestSetDocuments` seals its page tokens: they are bound to the caller and the
 * listing and expire after an hour, and this table keeps every page's token for as
 * long as the page is open, so a page turn or a refresh an hour later is refused
 * with `BAD_CURSOR`. That used to land in the generic "Failed to load test set
 * documents" banner, which reads as a server fault and offers no way forward. It is
 * handled the way the other listings handle it: the rows shown stay, paging is off,
 * and `ListRestartAlert` loads the list again from its first page.
 *
 * Asserted at source level, following the sibling tests in this directory — the page
 * needs the GraphQL client, settings, role and generator hooks to render. The
 * alert's behaviour is render-tested in GenerateDraftLabelsModal.test.tsx, which
 * pages the same listing.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const DETAIL = readFileSync(join(__dirname, '..', 'TestSetDetail.tsx'), 'utf-8');

const fetchPageCatch = (): string => {
  const start = DETAIL.indexOf('const fetchPage = useCallback(');
  const body = DETAIL.slice(start, DETAIL.indexOf('[testSetId, searchText]', start));
  return body.slice(body.indexOf('} catch (err) {'));
};

describe('a refused page token on the test set detail table', () => {
  it('is recognised before the generic load error', () => {
    const handler = fetchPageCatch();
    const refused = handler.indexOf('isRefusedPageToken(err)');
    const generic = handler.indexOf('messages.loadFailed');
    expect(DETAIL).toMatch(/defaultMessage: 'Failed to load test set documents\. Please try again\.'/);
    expect(refused).toBeGreaterThan(-1);
    expect(generic).toBeGreaterThan(refused);
    // Only a request that carried a token can have had it refused.
    expect(handler).toMatch(/tokens\[pageIndex - 1\] && isRefusedPageToken\(err\)/);
  });

  it('drops every held token and turns paging off', () => {
    const handler = fetchPageCatch();
    expect(handler).toMatch(/setTokenRefused\(true\)/);
    expect(handler).toMatch(/setPageTokens\(\[null\]\)/);
    expect(handler).toMatch(/setHasMore\(false\)/);
    // The index goes back with the tokens, or a later refetch of "the current page"
    // loads page 1 and files its token under the refused page's index.
    expect(handler).toMatch(/setCurrentPageIndex\(1\)/);
    expect(DETAIL).toMatch(/disabled=\{tokenRefused\}/);
  });

  it('offers to load the list from its first page, and Refresh does the same', () => {
    expect(DETAIL).toMatch(/<ListRestartAlert onRestart=\{restartFromFirstPage\}/);
    const restart = DETAIL.slice(DETAIL.indexOf('const restartFromFirstPage = () => {'));
    expect(restart.slice(0, restart.indexOf('};'))).toMatch(/fetchPage\(1, \[null\]\)/);
    expect(DETAIL).toMatch(/tokenRefused \? restartFromFirstPage\(\)/);
  });
});
