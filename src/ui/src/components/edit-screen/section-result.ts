// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Reading a section result (or its draft) for the edit page, through a server-issued
// presigned URL, so the bytes come straight from S3.
import { defineMessages, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { getFilePresignedUrl } from '../../graphql/generated';
import { UiError } from '../../hooks/utils/graphql-error';
import type { LoadedSection } from './types';

const client = generateClient();

const messages = defineMessages<{ noUrl: NoMessageValues; fetchFailed: { readonly status: string } }>({
  noUrl: {
    id: 'editScreen.sectionResult.noUrl',
    defaultMessage: 'No presigned URL returned by server',
    description:
      "Why a section's data could not be loaded on an edit page, after the sentence that says what failed: the server gave no address to read the data from.",
  },
  fetchFailed: {
    id: 'editScreen.sectionResult.fetchFailed',
    defaultMessage: 'S3 fetch failed: {status}',
    description:
      "Why a section's data could not be loaded on an edit page, after the sentence that says what failed: the storage (Amazon S3) refused to send it. Keep S3 as it is. {status} is the HTTP status code, such as 403.",
  },
});

/** Read a section result (or its draft) through a server-issued presigned URL. */
export const fetchSectionResult = async (s3Uri: string): Promise<LoadedSection> => {
  const response = await client.graphql({ query: getFilePresignedUrl, variables: { s3Uri } });
  const presignedUrl = response.data?.getFilePresignedUrl?.presignedUrl;
  if (!presignedUrl) throw new UiError(messages.noUrl);
  const s3Response = await fetch(presignedUrl);
  if (!s3Response.ok) throw new UiError(messages.fetchFailed, { status: String(s3Response.status) });
  const text = await s3Response.text();
  return { data: JSON.parse(text) as Record<string, unknown>, raw: text };
};
