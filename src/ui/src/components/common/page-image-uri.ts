// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The page image to show a person: a page's `ReviewImageUri` when a pipeline hook
 * set one, otherwise its `ImageUri`.
 *
 * `ImageUri` is the image the pipeline and its models read. The PII Anonymization
 * extension's tokenize-and-restore mode keeps a placeholder there in its text-only
 * mode, so no page image reaches a model, and writes the page with tokens drawn in
 * place of the values as the review image. Every screen that shows or exports a
 * page image goes through this, so a reviewer never sees the blank placeholder.
 */
export interface PageImageFields {
  ImageUri?: string | null;
  ReviewImageUri?: string | null;
}

export const displayImageUri = (page: PageImageFields | null | undefined): string | undefined =>
  page?.ReviewImageUri || page?.ImageUri || undefined;
