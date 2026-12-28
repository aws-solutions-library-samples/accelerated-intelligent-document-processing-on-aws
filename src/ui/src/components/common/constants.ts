// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// eslint-disable import/prefer-default-export

export const SYSTEM = 'System' as const;

/**
 * File extensions accepted for document processing upload (supports backend conversion).
 *
 * `.doc` is deliberately absent. It was offered here and routed by the backend for
 * every release that advertised it, but the Word converter reads the OOXML container
 * only (python-docx) and there is no pure-Python reader for the legacy OLE2 format,
 * so such a file converted to a single blank page and completed with no content —
 * silent data loss (GitHub #829). The backend now fails a legacy `.doc` with an
 * actionable message rather than blanking it; this list stops offering it in the
 * first place. Legacy `.xls` IS supported: pandas reads BIFF via `xlrd` (#800).
 */
export const SUPPORTED_UPLOAD_EXTENSIONS = '.pdf,.png,.jpg,.jpeg,.tiff,.tif,.xlsx,.xls,.csv,.docx,.txt' as const;

/** File extensions accepted for Discovery upload (PDF and images only — no backend conversion). */
export const SUPPORTED_DISCOVERY_EXTENSIONS = '.pdf,.png,.jpg,.jpeg,.tiff,.tif' as const;
