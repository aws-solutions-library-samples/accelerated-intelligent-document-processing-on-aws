// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What the profile-creating dialogs and buttons say about who may create a
// configuration profile, and under which names (#2366): Save current edits as new
// profile and Save as Profile in the configuration editor, Create profile in the
// Configuration Profiles table, and Create profile on the Discovery panels. The
// rule itself is `profileCreateRule` (utils/profile-create-rule.ts), a mirror of
// the server's; this file holds only the text and the hook that reads the caller.
import { useMemo } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import useUserRole from '../../hooks/use-user-role';
import { canCreateProfiles, profileCreateRule, ruleAllowsName, type ProfileCreateRule } from '../../utils/profile-create-rule';

export const profileCreateMessages = defineMessages<{
  patternsHint: { readonly patterns: string };
  nameOutsideScope: { readonly name: string; readonly patterns: string };
  nameExactEntry: { readonly name: string };
  exactScopeReason: NoMessageValues;
  noTenantReason: NoMessageValues;
}>({
  patternsHint: {
    id: 'configuration.profileCreate.patternsHint',
    defaultMessage: 'You can create profiles named {patterns}.',
    description:
      'Help text under the new profile name field, shown to an Author whose configuration scope is limited by name patterns. {patterns} is the comma-separated list of their patterns, such as claims-*.',
  },
  nameOutsideScope: {
    id: 'configuration.profileCreate.nameOutsideScope',
    defaultMessage: '"{name}" is outside your scope ({patterns}). Ask an Admin to add a scope entry that covers it.',
    description:
      "Error under the new profile name field when the typed name does not match any of the Author's scope patterns. {name} is the typed profile name; {patterns} is the comma-separated list of their patterns, such as claims-*.",
  },
  nameExactEntry: {
    id: 'configuration.profileCreate.nameExactEntry',
    defaultMessage:
      '"{name}" is in your scope by its exact name, which does not let you create it. Ask an Admin to create it, or to give you a scope pattern that covers it.',
    description:
      "Error under the new profile name field when the typed name is one of the Author's exact scope entries (not a pattern). {name} is the typed profile name.",
  },
  exactScopeReason: {
    id: 'configuration.profileCreate.exactScopeReason',
    defaultMessage:
      'Your configuration scope names profiles exactly, so you cannot create a new one. Ask an Admin to create it, or to give you a scope pattern that covers it.',
    description:
      'Why the Create profile and Save as Profile actions are disabled for an Author whose configuration scope lists exact profile names only. Shown as the disabled reason of those buttons and menu items.',
  },
  noTenantReason: {
    id: 'configuration.profileCreate.noTenantReason',
    defaultMessage:
      'You cannot create a profile: this stack keeps tenants apart, and your account resolves to no profile, either because it has no tenant or configuration scope or because the scope could not be checked. Reload the page to check again, or ask an Admin to grant you a scope.',
    description:
      'Why the Create profile and Save as Profile actions are disabled for an Author the server resolves to no profile: on a stack that isolates tenants, an account with no configuration scope, or one whose scope could not be read. A tenant is a customer or business unit whose profiles and documents are kept apart. Shown as the disabled reason of those buttons and menu items.',
  },
});

export interface ProfileCreateAbility {
  /** The rule for the signed-in caller; see `profileCreateRule`. */
  rule: ProfileCreateRule;
  /** True until the caller's role and scope have been read. */
  loading: boolean;
  /** Whether to offer a create action at all, enabled or not. */
  offered: boolean;
  /** Whether a create action is enabled. */
  enabled: boolean;
  /** Why a create action is disabled, when it is offered but not enabled. */
  disabledReason?: string;
  /** Help text naming the allowed names, for a caller scoped by pattern. */
  hint?: string;
  /** The error for a typed name the rule does not admit, or ''. */
  nameError: (name: string) => string;
}

/**
 * Whether the signed-in caller may create a configuration profile, with the text
 * that explains it. An Author scoped to exact names is offered the action disabled,
 * with the reason, rather than shown nothing, and so is one the server resolves to no
 * profile (`noTenant`).
 */
export const useProfileCreateAbility = (): ProfileCreateAbility => {
  const intl = useIntl();
  const { isAdmin, isAuthor, allowedConfigVersions, configScopeDenied, loading } = useUserRole();
  return useMemo(() => {
    const rule = profileCreateRule({ isAdmin, isAuthor, allowedConfigVersions, configScopeDenied });
    const enabled = !loading && canCreateProfiles(rule);
    const patterns = rule.kind === 'patterns' ? rule.patterns.join(', ') : '';
    return {
      rule,
      loading,
      offered: !loading && (enabled || rule.kind === 'exactScope' || rule.kind === 'noTenant'),
      enabled,
      disabledReason:
        rule.kind === 'exactScope'
          ? intl.formatMessage(profileCreateMessages.exactScopeReason)
          : rule.kind === 'noTenant'
            ? intl.formatMessage(profileCreateMessages.noTenantReason)
            : undefined,
      hint: rule.kind === 'patterns' ? intl.formatMessage(profileCreateMessages.patternsHint, { patterns }) : undefined,
      nameError: (name: string) => {
        const trimmed = name.trim();
        if (!trimmed || rule.kind !== 'patterns' || ruleAllowsName(rule, trimmed)) return '';
        if (rule.exact.includes(trimmed)) return intl.formatMessage(profileCreateMessages.nameExactEntry, { name: trimmed });
        return intl.formatMessage(profileCreateMessages.nameOutsideScope, { name: trimmed, patterns });
      },
    };
  }, [intl, isAdmin, isAuthor, allowedConfigVersions, configScopeDenied, loading]);
};
