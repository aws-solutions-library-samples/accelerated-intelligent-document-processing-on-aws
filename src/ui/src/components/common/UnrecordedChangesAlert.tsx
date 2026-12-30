// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import { Alert } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';

/** Renders a `<strong>...</strong>` element value. */
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

const messages = defineMessages<{
  header: NoMessageValues;
  bodyRevision: { readonly profileName: string; readonly revision: string; readonly strong: MessageTag };
  bodyPublished: { readonly profileName: string; readonly strong: MessageTag };
}>({
  header: {
    id: 'configuration.unrecordedChanges.header',
    defaultMessage: 'New documents do not run this configuration',
    description:
      'Header of a warning on the Configuration page: the configuration shown for a profile is not the revision (saved snapshot) that newly processed documents use.',
  },
  bodyRevision: {
    id: 'configuration.unrecordedChanges.bodyRevision',
    defaultMessage:
      'The configuration of <strong>{profileName}</strong> was changed without recording a revision, so documents processed with this profile still run <strong>{revision}</strong>. Make any change and save the profile to record a revision that matches what is shown here; saving it unchanged does not.',
    description:
      'Body of the unrecorded-changes warning on the Configuration page, when the published revision number is known. {profileName} is the configuration profile name, shown as stored; {revision} is the published revision as the letter r and its number, such as r3, a technical label shown as it is. The two <strong> tags show their text in bold.',
  },
  bodyPublished: {
    id: 'configuration.unrecordedChanges.bodyPublished',
    defaultMessage:
      'The configuration of <strong>{profileName}</strong> was changed without recording a revision, so documents processed with this profile still run <strong>its published revision</strong>. Make any change and save the profile to record a revision that matches what is shown here; saving it unchanged does not.',
    description:
      'Body of the unrecorded-changes warning on the Configuration page, when the published revision number is not known. {profileName} is the configuration profile name, shown as stored. The two <strong> tags show their text in bold.',
  },
});

interface UnrecordedChangesAlertProps {
  profileName: string;
  /** The revision new documents are pinned to. */
  publishedRevision?: number | null;
  /** From `listConfigProfileRevisions.profileMatchesPublished`; renders only on `false`. */
  profileMatchesPublished: boolean | null;
}

/**
 * Says so when a profile's configuration is not the revision documents run.
 *
 * New documents are pinned to a profile's published revision. A save that
 * recorded no revision (discovery's saves did, before #1778) leaves the
 * configuration the editor shows different from that revision, and without this
 * the editor labels it with the revision's number as if they were the same.
 * Renders nothing unless the server has established the difference: `null`
 * (no history, or nothing to compare) is not a warning.
 */
const UnrecordedChangesAlert = ({
  profileName,
  publishedRevision,
  profileMatchesPublished,
}: UnrecordedChangesAlertProps): React.JSX.Element | null => {
  const intl = useIntl();
  if (profileMatchesPublished !== false) return null;
  return (
    <Alert type="warning" header={intl.formatMessage(messages.header)}>
      {publishedRevision ? (
        <FormattedMessage {...messages.bodyRevision} values={{ profileName, revision: `r${publishedRevision}`, strong }} />
      ) : (
        <FormattedMessage {...messages.bodyPublished} values={{ profileName, strong }} />
      )}
    </Alert>
  );
};

export default UnrecordedChangesAlert;
