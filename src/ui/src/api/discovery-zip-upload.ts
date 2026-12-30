// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { defineMessages, type NoMessageValues } from 'react-intl';
import { generateClient } from './client-shim';
import { UiError } from '../hooks/utils/graphql-error';
import { uploadMultiDocDiscoveryZip } from '../graphql/generated';

const client = generateClient();

const messages = defineMessages<{
  noUploadUrl: NoMessageValues;
  uploadHttpError: { readonly status: string; readonly statusText: string };
  uploadHttpStatus: { readonly status: string };
}>({
  noUploadUrl: {
    id: 'common.discoveryZipUpload.noUploadUrl',
    defaultMessage: 'Failed to get an upload URL',
    description: 'Error shown when the server gave no address to upload the zip of documents for multi-document discovery to.',
  },
  uploadHttpError: {
    id: 'common.discoveryZipUpload.uploadHttpError',
    defaultMessage: 'Upload failed: HTTP {status} {statusText}',
    description:
      "Error shown when the storage refused the upload of the zip of documents for multi-document discovery. Keep HTTP as it is. {status} is the HTTP status code, such as 403; {statusText} is the storage's own short text for it, such as Forbidden, shown as it is.",
  },
  uploadHttpStatus: {
    id: 'common.discoveryZipUpload.uploadHttpStatus',
    defaultMessage: 'Upload failed: HTTP {status}',
    description:
      'Error shown when the storage refused the upload of the zip of documents for multi-document discovery and gave no text. Keep HTTP as it is. {status} is the HTTP status code, such as 403.',
  },
});

export const DISCOVERY_ZIP_CONTENT_TYPE = 'application/zip';

interface DiscoveryZipUploadResponse {
  data?: { uploadMultiDocDiscoveryZip?: { presignedUrl?: string; objectKey?: string } };
}

/**
 * Uploads a zip of documents for multi-document discovery and returns its object key.
 *
 * `uploadMultiDocDiscoveryZip` answers with a presigned S3 PUT URL signed for
 * `Content-Type: application/zip`, not the presigned POST form the other upload
 * mutations return. Every caller uploads the zip through this function.
 */
export const uploadDiscoveryZip = async (zipFile: File, configVersion: string): Promise<string> => {
  const response = (await client.graphql({
    query: uploadMultiDocDiscoveryZip,
    variables: { fileName: zipFile.name, fileSize: zipFile.size, configVersion },
  })) as DiscoveryZipUploadResponse;
  const upload = response?.data?.uploadMultiDocDiscoveryZip;
  if (!upload?.presignedUrl || !upload?.objectKey) {
    throw new UiError(messages.noUploadUrl);
  }
  const result = await fetch(upload.presignedUrl, {
    method: 'PUT',
    body: zipFile,
    headers: { 'Content-Type': DISCOVERY_ZIP_CONTENT_TYPE },
  });
  if (!result.ok) {
    const status = String(result.status);
    throw result.statusText
      ? new UiError(messages.uploadHttpError, { status, statusText: result.statusText })
      : new UiError(messages.uploadHttpStatus, { status });
  }
  return upload.objectKey;
};
