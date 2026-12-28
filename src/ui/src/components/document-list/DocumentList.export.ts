// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Text the bulk export writes into the archive, which stays English by design: it goes into the
 * archive's manifest.json, a file read by tools and by support, not by the person using the page.
 */
import type { ExportErrorEntry } from '../document-panel/document-export';

/**
 * The manifest entry for a selected document whose details could not be fetched, so the archive
 * holds its attributes only. `path` and `message` are written as is.
 */
export const hydrationErrorEntry = (objectKey: string): ExportErrorEntry => ({
  path: '(document details)',
  document: objectKey,
  message: 'Could not fetch document details — only document attributes were exported for this document',
});
