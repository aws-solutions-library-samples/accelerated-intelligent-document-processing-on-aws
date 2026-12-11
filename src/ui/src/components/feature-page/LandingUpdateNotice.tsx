// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React from 'react';
import { Box, Button, SpaceBetween, StatusIndicator } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';

const messages = defineMessages<{
  updateAvailable: { readonly version: string };
  update: NoMessageValues;
}>({
  updateAvailable: {
    id: 'featurePage.landing.updateAvailable',
    defaultMessage: 'Update available: v{version}',
    description:
      'One-line notice above the extension that is the home page of the application, shown only when a newer version of the extension is published. {version} is that version number, such as 1.2.0.',
  },
  update: {
    id: 'featurePage.landing.update',
    defaultMessage: 'Update',
    description:
      'Link-style button after the Update available notice on the home-page extension, for Admin users only; opens the stack update in a new tab.',
  },
});

/**
 * The version notice of the landing feature: one line, rendered only when an
 * update is available, with the Update action for an Admin. Other features keep
 * the full `UpdateAvailableBanner` / `UpToDateBanner` pair.
 */
const LandingUpdateNotice = ({
  latestVersion,
  onUpdate,
  loading,
}: {
  latestVersion: string;
  /** Admin only; without it the notice has no action. */
  onUpdate?: () => void;
  loading?: boolean;
}): React.JSX.Element => (
  <Box data-testid="landing-update-notice">
    <SpaceBetween direction="horizontal" size="xs" alignItems="center">
      <StatusIndicator type="info">
        <FormattedMessage {...messages.updateAvailable} values={{ version: latestVersion }} />
      </StatusIndicator>
      {onUpdate && (
        <Button variant="inline-link" loading={loading} onClick={onUpdate}>
          <FormattedMessage {...messages.update} />
        </Button>
      )}
    </SpaceBetween>
  </Box>
);

export default LandingUpdateNotice;
