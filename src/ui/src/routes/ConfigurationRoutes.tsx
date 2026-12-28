// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// /documents/config: Configuration › View/Edit Configuration. The list of configuration
// profiles is `config`, and one profile's page is `config/:profile`. Both are mounted by
// GenAIIDPLayout above its `*` catch-all; a document key is one encoded segment, so it
// never reaches `config/:profile`.
import React from 'react';
import { Navigate, useLocation, useParams } from 'react-router';

import ConfigurationProfilesPage from '../components/configuration-layout/ConfigurationProfilesPage';
import ConfigurationLayout from '../components/configuration-layout/ConfigurationLayout';
import { configurationProfilePath } from './constants';

/**
 * The profile list. A link from before the profile had its own page names the profile
 * as `?version=`; it is sent to that profile's page with every other query parameter
 * (`tab`, `highlight`) kept, so Inbox messages, bookmarks and copied links still land
 * on the tab they named.
 */
export const ConfigurationProfilesRoute = (): React.JSX.Element => {
  const { search } = useLocation();
  const params = new URLSearchParams(search);
  const profile = params.get('version');
  if (profile) {
    params.delete('version');
    const rest = params.toString();
    return <Navigate replace to={`${configurationProfilePath(profile)}${rest ? `?${rest}` : ''}`} />;
  }
  return <ConfigurationProfilesPage />;
};

/** One profile's page, keyed on the profile so nothing edited in one carries over to another. */
export const ConfigurationProfileRoute = (): React.JSX.Element => {
  const { profile = '' } = useParams();
  return <ConfigurationLayout key={profile} />;
};
