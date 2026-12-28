// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// The server refuses saveMode "replace" on the active configuration profile: replace
// clears the profile's classes before discovery runs, and documents arriving during
// the run would be classified against an empty list. The panels apply the same rule
// before submitting, so the user is told before anything is uploaded.

import { defineMessages, type NoMessageValues } from 'react-intl';

export const replaceGuardMessages = defineMessages<{ replaceOnActive: NoMessageValues }>({
  replaceOnActive: {
    id: 'discovery.replaceGuard.replaceOnActive',
    defaultMessage:
      "Replace can't be used on the active configuration profile, because documents being processed would be classified against an empty class list while discovery runs. Choose Add to existing schema, or discover into another profile and activate it afterwards.",
    description:
      'Error shown on the Discovery upload forms (single document, policy and multiple documents) when Replace existing schema is chosen with the active configuration profile. "Add to existing schema" names the other save mode of the same form.',
  },
});

interface VersionLike {
  versionName: string;
  isActive?: boolean | null;
}

export function isReplaceOnActive(saveMode: string, selectedProfile: string | null | undefined, versions: readonly VersionLike[]): boolean {
  if (saveMode !== 'replace' || !selectedProfile) return false;
  return versions.some((v) => v.versionName === selectedProfile && !!v.isActive);
}

// The English of the refusal, for the Multiple Documents tab until it formats the message itself.
export const REPLACE_ON_ACTIVE_MESSAGE = replaceGuardMessages.replaceOnActive.defaultMessage;
