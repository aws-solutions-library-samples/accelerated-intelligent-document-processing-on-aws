// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * A configuration profile as the exports write it: the Test Studio CSV and JSON downloads and the
 * document list's Excel export. English by design, in every language of the UI: the files are
 * read by other tools. The screens show a profile with `formatConfigVersionLink` instead.
 */
import type { ConfigVersion } from './configVersionUtils';

/** The pinned revision, e.g. " r7"; empty when nothing was pinned (as on the screens). */
const revisionSuffix = (configRevision: number | null | undefined): string =>
  configRevision === null || configRevision === undefined ? '' : ` r${configRevision}`;

export const formatConfigVersionText = (
  configVersion: string | null | undefined,
  versions: ConfigVersion[],
  configRevision?: number | null,
): string => {
  if (!configVersion) return 'N/A';

  const versionFromList = versions.find((v) => v.versionName === configVersion);
  const suffix = revisionSuffix(configRevision);

  // If version not found in current versions list, show as deleted
  if (!versionFromList) {
    return `${configVersion}${suffix} (deleted)`;
  }

  return `${configVersion}${suffix}`;
};
