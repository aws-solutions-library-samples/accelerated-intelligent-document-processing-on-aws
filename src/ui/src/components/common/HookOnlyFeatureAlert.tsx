// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React from 'react';
import { Alert } from '@cloudscape-design/components';
import { FormattedMessage } from 'react-intl';

import { hookOnlyFeatureMessage } from './hook-only-messages';

/**
 * Shown in place of a feature's controls while the active configuration profile is
 * hook-only and the feature has no hook path (`refusedFeatures` of
 * constants/hook-only-policy.json). `feature` is that key.
 */
const HookOnlyFeatureAlert = ({ feature }: { feature: string }): React.JSX.Element => (
  <Alert type="info" data-testid={`hook-only-${feature}`}>
    <FormattedMessage {...hookOnlyFeatureMessage(feature)} />
  </Alert>
);

export default HookOnlyFeatureAlert;
