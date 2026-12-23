// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Breadcrumbs of the Configuration Profiles list (/documents/config) and of one
// profile's page (/documents/config/:profile).
import React from 'react';
import { useParams } from 'react-router';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { BreadcrumbGroup } from '@cloudscape-design/components';
import { DOCUMENTS_PATH, CONFIGURATION_PATH, DEFAULT_PATH, configurationProfileHref } from '../../routes/constants';

const messages = defineMessages<{
  root: NoMessageValues;
  documents: NoMessageValues;
  profiles: NoMessageValues;
  profile: { readonly profile: string };
  ariaLabel: NoMessageValues;
}>({
  root: {
    id: 'breadcrumbs.configuration.root',
    defaultMessage: 'Document Processing',
    description: 'First crumb of the breadcrumb trail on the Configuration pages: the application home, which opens the document list.',
  },
  documents: {
    id: 'breadcrumbs.configuration.documents',
    defaultMessage: 'Documents',
    description: 'Second crumb of the breadcrumb trail on the Configuration pages: the document list.',
  },
  profiles: {
    id: 'breadcrumbs.configuration.profiles',
    defaultMessage: 'Configuration Profiles',
    description: 'Crumb of the breadcrumb trail on the Configuration pages: the list of configuration profiles.',
  },
  profile: {
    id: 'breadcrumbs.configuration.profile',
    defaultMessage: 'Configuration: {profile}',
    description: "Last crumb of the breadcrumb trail on a configuration profile's page. {profile} is the profile name.",
  },
  ariaLabel: {
    id: 'breadcrumbs.configuration.ariaLabel',
    defaultMessage: 'Breadcrumbs',
    description: 'Screen-reader name of the breadcrumb navigation landmark on the Configuration pages.',
  },
});

const Breadcrumbs = (): React.JSX.Element => {
  const intl = useIntl();
  const { profile } = useParams();
  const items = [
    { text: intl.formatMessage(messages.root), href: `#${DEFAULT_PATH}` },
    { text: intl.formatMessage(messages.documents), href: `#${DOCUMENTS_PATH}` },
    { text: intl.formatMessage(messages.profiles), href: `#${CONFIGURATION_PATH}` },
    ...(profile ? [{ text: intl.formatMessage(messages.profile, { profile }), href: configurationProfileHref(profile) }] : []),
  ];
  return <BreadcrumbGroup ariaLabel={intl.formatMessage(messages.ariaLabel)} items={items} />;
};

export default Breadcrumbs;
