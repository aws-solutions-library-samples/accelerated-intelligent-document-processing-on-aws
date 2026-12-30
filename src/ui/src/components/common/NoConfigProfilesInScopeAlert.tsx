// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useContext } from 'react';
import { Alert } from '@cloudscape-design/components';
import { createIntl, defineMessages, IntlContext, type NoMessageValues } from 'react-intl';

const messages = defineMessages<{ header: NoMessageValues; body: NoMessageValues }>({
  header: {
    id: 'configuration.noProfilesInScope.header',
    defaultMessage: 'No configuration profiles in your scope',
    description:
      'Header of an information alert shown in place of a configuration when the signed-in account may use no existing configuration profile.',
  },
  body: {
    id: 'configuration.noProfilesInScope.body',
    defaultMessage:
      "Your account can use only the configuration profiles in its scope, and none of this deployment's profiles are in it. Ask an administrator to add one to your scope.",
    description:
      "Body of the alert shown when the signed-in account's scope (the configuration profiles it may use) holds none of the deployment's profiles.",
  },
});

const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/**
 * Shown in place of a configuration when the caller's scope holds no existing profile.
 *
 * Capacity Planning renders it too, and that screen's tests mount no `IntlProvider` until the
 * screen itself is converted, so without one the alert is worded in English, as the profile
 * hooks are (`use-configuration-versions.ts`). The app always mounts the provider.
 */
const NoConfigProfilesInScopeAlert = (): React.JSX.Element => {
  const intl = useContext(IntlContext) ?? englishIntl;
  return (
    <Alert type="info" header={intl.formatMessage(messages.header)}>
      {intl.formatMessage(messages.body)}
    </Alert>
  );
};

export default NoConfigProfilesInScopeAlert;
