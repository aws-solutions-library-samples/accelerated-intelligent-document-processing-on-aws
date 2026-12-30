// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { Link } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';
import { configurationProfileHref } from '../../../routes/constants';
import { colorTextStatusInactive } from '@cloudscape-design/design-tokens';

export { formatConfigVersionText } from './configVersionUtils.export';

export interface ConfigVersion {
  version?: string;
  versionName: string;
  description?: string;
  created?: string;
  isActive?: boolean;
  managed?: boolean;
  /** Only an Admin may write this profile (`default` or stack-managed), as the server decides it. */
  adminOnlyWrite?: boolean | null;
  [key: string]: unknown;
}

const messages = defineMessages<{ notAvailable: NoMessageValues }>({
  notAvailable: {
    id: 'testStudio.configVersion.notAvailable',
    defaultMessage: 'N/A',
    description:
      'Shown in place of a configuration profile name (in Test Studio, the document list and panel, and Discovery) when the document, run or job records none. Not applicable; keep it as short.',
  },
});

/**
 * Suffix naming the pinned revision, e.g. " r7".
 *
 * Empty when nothing was pinned: a profile with no revision history is the normal
 * state on a deployment that has not saved a configuration since revisions were
 * introduced, and "r?" would imply information that does not exist.
 */
const revisionSuffix = (configRevision: number | null | undefined): string =>
  configRevision === null || configRevision === undefined ? '' : ` r${configRevision}`;

/**
 * A document's or a run's profile: a link to the profile's page, struck through when
 * the profile is not in `versions`. `linked: false` gives the name as text, for a
 * caller who does not open the Configuration page (`CONFIGURATION_ROLES`), so the
 * link does not lead to the access notice. No profile renders as N/A, in the UI's language.
 */
export const formatConfigVersionLink = (
  configVersion: string | null | undefined,
  versions: ConfigVersion[],
  _maxDescLength = 10,
  configRevision?: number | null,
  linked = true,
): React.JSX.Element | string => {
  if (!configVersion) return <FormattedMessage {...messages.notAvailable} />;

  const versionFromList = versions.find((v) => v.versionName === configVersion);
  const suffix = revisionSuffix(configRevision);

  // If version not found in current versions list, show as deleted
  if (!versionFromList) {
    return (
      <span style={{ textDecoration: 'line-through', color: colorTextStatusInactive }}>
        {configVersion}
        {suffix}
      </span>
    );
  }

  if (!linked) return `${configVersion}${suffix}`;

  return (
    <Link href={configurationProfileHref(configVersion)}>
      {configVersion}
      {suffix}
    </Link>
  );
};
