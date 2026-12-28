// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The typed call that reads one page of a document's history (listDocumentHistory).
import { generateClient } from '../../api/client-shim';
import { listDocumentHistory as listDocumentHistoryQuery } from '../../graphql/generated';
import type { DocumentHistoryKind, ListDocumentHistoryQuery } from '../../graphql/generated/operation-types';
import { raisedErrorMessages, UiError } from '../../hooks/utils/graphql-error';

const client = generateClient();

export type DocumentHistoryPage = ListDocumentHistoryQuery['listDocumentHistory'];
/** One history entry; `details` is a JSON string. */
export type DocumentHistoryEntry = DocumentHistoryPage['entries'][number];
export type { DocumentHistoryKind };

/** Entries asked for per page (the server's default; it allows up to 200). */
export const HISTORY_PAGE_SIZE = 50;

/** One page of the document's history, newest first, of the entries `kind` selects. */
export const listDocumentHistory = async (variables: {
  objectKey: string;
  kind: DocumentHistoryKind;
  limit?: number;
  nextToken?: string | null;
}): Promise<DocumentHistoryPage> => {
  const response = await client.graphql({ query: listDocumentHistoryQuery, variables: { limit: HISTORY_PAGE_SIZE, ...variables } });
  const page = response?.data?.listDocumentHistory;
  if (!page) throw new UiError(raisedErrorMessages.noResult, { operation: 'listDocumentHistory' });
  return page;
};
