// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Submits a document for reprocessing (processChanges). Shared by the edit page's Process
// Changes on a direct edit and the document page's Edit Page Grouping (Save and
// Re-extract), Re-extract Sections, Edit Page Text and Reset Page Class.
import { defineMessages, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { processChanges } from '../../graphql/generated';
import type { ModifiedPageInput, ModifiedSectionInput } from '../../graphql/generated/operation-types';
import { UiError } from '../../hooks/utils/graphql-error';

const client = generateClient();

const messages = defineMessages<{ timedOut: NoMessageValues; noResponse: NoMessageValues }>({
  timedOut: {
    id: 'common.processChanges.timedOut',
    defaultMessage: 'Request timed out after 30 seconds',
    description:
      'Error shown when the request to reprocess a document (Process Changes, Re-extract, Edit Page Text, Reset Page Class) got no answer within 30 seconds; the document may still be reprocessed.',
  },
  noResponse: {
    id: 'common.processChanges.noResponse',
    defaultMessage: 'Failed to process changes - no response received',
    description:
      'Error shown when the server refused to reprocess a document (Process Changes, Re-extract, Edit Page Text, Reset Page Class) and gave no reason.',
  },
});

/** How long to wait for the server before reporting a timeout. */
export const PROCESS_CHANGES_TIMEOUT_MS = 30000;

/**
 * Reprocess the document. With no section or page changes the run starts at policy
 * rule validation (the server decides, and extracts a section that has no result); a
 * modified section is extracted again; a modified page has its text re-read
 * (`textModified`) or the document classified again (`classReset`).
 * `modifiedPages` is sent only when there are some. Throws with the server's message
 * when the request is refused or times out.
 */
export const submitProcessChanges = async (
  objectKey: string,
  modifiedSections: ModifiedSectionInput[] = [],
  modifiedPages: ModifiedPageInput[] = [],
): Promise<void> => {
  const variables = { objectKey, modifiedSections, ...(modifiedPages.length > 0 ? { modifiedPages } : {}) };
  const result = await Promise.race([
    client.graphql({ query: processChanges, variables }),
    new Promise<never>((_, reject) => {
      setTimeout(() => reject(new UiError(messages.timedOut)), PROCESS_CHANGES_TIMEOUT_MS);
    }),
  ]);
  const response = result.data.processChanges;
  if (!response?.success) {
    const message = response?.message as string | null | undefined;
    throw message ? new Error(message) : new UiError(messages.noResponse);
  }
};
