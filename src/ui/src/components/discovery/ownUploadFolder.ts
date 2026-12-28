// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The folder of the signed-in user's own uploads in the Discovery bucket. Every
// discovery upload is stored under the uploader's Cognito `sub`
// (`discovery-uploads/<sub>/...`), and startMultiDocDiscovery reads a
// Discovery-bucket folder only when it lies there, so the S3 path form offers this
// folder rather than asking for a path the user is never shown. The server still
// decides: this only fills the field.
import { defineMessages } from 'react-intl';

/** The key prefix of the user's own single-document discovery uploads. */
export const ownDiscoveryUploadFolder = (subject: string | null | undefined): string | null =>
  subject ? `discovery-uploads/${subject}/` : null;

/**
 * The prefix the field should hold after the source bucket changes to `bucket`.
 *
 * Choosing the Discovery bucket fills an empty field, or one still holding the
 * folder filled before, with the user's own folder. Choosing another bucket clears
 * a field that still holds that folder, which means nothing there. Anything the
 * user typed is kept.
 */
export const prefixForBucket = (
  bucket: string | undefined,
  discoveryBucket: string | undefined,
  currentPrefix: string,
  ownFolder: string | null,
): string => {
  const untouched = currentPrefix === '' || currentPrefix === ownFolder;
  if (!untouched) return currentPrefix;
  if (bucket && bucket === discoveryBucket && ownFolder) return ownFolder;
  return '';
};

export const ownUploadFolderMessages = defineMessages<{
  discoveryBucketHint: { readonly folder: string };
}>({
  discoveryBucketHint: {
    id: 'discovery.multiDoc.ownUploadFolder.discoveryBucketHint',
    defaultMessage: 'In the Discovery bucket, only your own uploads can be read: use a folder under {folder}.',
    description:
      'Constraint text under the S3 Prefix field of the multi-document discovery form, shown when the Discovery bucket is the source. {folder} is the key prefix of the uploads of the signed-in user, such as discovery-uploads/1234abcd-.../.',
  },
});
