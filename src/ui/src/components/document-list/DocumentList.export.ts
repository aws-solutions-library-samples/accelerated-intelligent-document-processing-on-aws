// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The entry the bulk export records for a document whose details could not be fetched. The
 * archive's manifest.json, a file read by tools and by support, keeps the English; the download
 * dialog shows the same entry in the UI's language (`shown`).
 */
import { defineMessages, type NoMessageValues } from 'react-intl';

import type { ExportErrorEntry } from '../document-panel/document-export';

const messages = defineMessages<{ detailsPath: NoMessageValues; detailsUnavailable: NoMessageValues }>({
  detailsPath: {
    id: 'documents.export.detailsPath',
    defaultMessage: '(document details)',
    description:
      'In the list of what could not be downloaded, in the download dialog: stands where a file path goes, for the details of a document, which are not a file. Keep the parentheses.',
  },
  detailsUnavailable: {
    id: 'documents.export.detailsUnavailable',
    defaultMessage: 'Could not fetch document details — only document attributes were exported for this document',
    description:
      "In the list of what could not be downloaded, in the download dialog: the document's details could not be read, so the download holds only the document's attributes (its columns in the document list).",
  },
});

/**
 * The manifest entry for a selected document whose details could not be fetched, so the archive
 * holds its attributes only. `path` and `message` are the English the manifest records.
 */
export const hydrationErrorEntry = (objectKey: string): ExportErrorEntry => ({
  path: String(messages.detailsPath.defaultMessage),
  document: objectKey,
  message: String(messages.detailsUnavailable.defaultMessage),
  shown: { path: messages.detailsPath, message: messages.detailsUnavailable },
});
