// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Which configuration profiles the Discovery panels offer as the profile to save
// into. Discovery saves what it finds into the chosen profile, and the server
// refuses a caller who is not an Admin a write into `default` or a stack-managed
// profile (ConfigurationManager.profile_write_refusal); a new profile is made with
// Create profile, which an Author may use within their scope. The profile listing reports that
// decision per profile as `adminOnlyWrite`, so this reads it rather than restating
// the rule. Hiding a profile is only a convenience: the server still decides.
import { defineMessages, type NoMessageValues } from 'react-intl';
import type { ConfigVersion } from '../test-studio/utils/configVersionUtils';

/**
 * Whether the current user may save discovery results into `version`.
 *
 * An Admin may write every profile. Anyone else may write a profile the server
 * reported as not Admin-only; a profile it reported nothing for counts as
 * Admin-only, so a missing field never offers a profile the server would refuse.
 */
export const mayWriteProfile = (version: ConfigVersion | undefined, isAdmin: boolean): boolean =>
  isAdmin || version?.adminOnlyWrite === false;

/** The picker options whose profile the current user may write, in their order. */
export const writableProfileOptions = <T extends { value?: string }>(options: T[], versions: ConfigVersion[], isAdmin: boolean): T[] => {
  if (isAdmin) return options;
  const byName = new Map(versions.map((version) => [version.versionName, version]));
  return options.filter((option) => option.value !== undefined && mayWriteProfile(byName.get(option.value), false));
};

export const writableProfileMessages = defineMessages<{
  noneWritableHeader: NoMessageValues;
  noneWritable: NoMessageValues;
  noneWritablePlaceholder: NoMessageValues;
  pickerDescription: NoMessageValues;
}>({
  noneWritableHeader: {
    id: 'discovery.writableProfiles.noneWritableHeader',
    defaultMessage: 'No configuration profile you can save to',
    description:
      'Header of the alert on the Discovery upload forms when the signed-in user, who is not an Admin, may write none of the listed configuration profiles.',
  },
  noneWritable: {
    id: 'discovery.writableProfiles.noneWritable',
    defaultMessage:
      'Discovery saves what it finds into a configuration profile. The default profile and stack-managed profiles can be changed by an Admin only. Create a profile with Create profile if your configuration scope allows it, or ask an Admin to create one for you.',
    description:
      'Body of the alert on the Discovery upload forms when the signed-in user, who is not an Admin, may write none of the listed configuration profiles. "default" is the name of the built-in profile.',
  },
  noneWritablePlaceholder: {
    id: 'discovery.writableProfiles.noneWritablePlaceholder',
    defaultMessage: 'No profile you can save to',
    description:
      'Placeholder of the configuration profile picker on the Discovery upload forms when the user may write none of the profiles.',
  },
  pickerDescription: {
    id: 'discovery.writableProfiles.pickerDescription',
    defaultMessage: 'Select the configuration profile to save the discovered schema to. Only the profiles you can change are listed.',
    description: 'Help text of the configuration profile picker on the Discovery upload forms, shown to a user who is not an Admin.',
  },
});
