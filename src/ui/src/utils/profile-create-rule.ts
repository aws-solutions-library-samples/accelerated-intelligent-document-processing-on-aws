// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Whether the signed-in caller may create a configuration profile, and under which
 * names (#2366).
 *
 * The rule is the server's (`profile_create_refusal` in
 * `idp_common/config/configuration_manager.py`); this decides only what the UI
 * offers and explains, so that **Save as Profile**, **Create profile** and
 * discovery's **Create profile** are shown to the people who may use them and say
 * which names are allowed:
 *
 * - an Admin may create any profile;
 * - an Author with no scope may create a profile under any new name;
 * - an Author scoped by pattern only under a name one of their patterns matches;
 * - an Author scoped to exact names only, and every other role, creates nothing.
 *
 * `default` and the stack-managed profile names are Admin-only whatever the scope.
 *
 * Under `TenantIsolationMode=Strict`, or an external tenant grant, the server resolves
 * an unscoped Author to a scope that matches nothing (`unscoped_is_denied` in
 * `config_scope.py`) while the stored scope is empty. `getMyProfile` reports that as
 * `configScopeDenied`, so such an Author creates nothing (`noTenant`).
 * An existing profile's name is refused by each dialog's own uniqueness check, and
 * a stack-managed name no profile holds yet is refused by the server, whose message
 * the dialog shows.
 */

import { scopeAllowsCreate, scopeEntries, scopePatterns, isScopeRestricted, type ConfigVersionScope } from './config-scope';

export type ProfileCreateRule =
  /** Any new name: an Admin, or an Author with no scope. */
  | { kind: 'any' }
  /**
   * A name one of `patterns` matches: an Author scoped by pattern. `exact` holds
   * their exact entries, which are in scope but grant no create.
   */
  | { kind: 'patterns'; patterns: string[]; exact: string[] }
  /** No new profile: an Author scoped to exact names only. */
  | { kind: 'exactScope' }
  /** No new profile: an Author the server resolves to no profile (`configScopeDenied`). */
  | { kind: 'noTenant' }
  /** No new profile: a role that cannot write configuration. */
  | { kind: 'role' };

interface Caller {
  isAdmin: boolean;
  isAuthor: boolean;
  allowedConfigVersions: ConfigVersionScope;
  /** The server resolves the caller's scope to no profile; see `useUserRole`. */
  configScopeDenied?: boolean;
}

export const profileCreateRule = ({ isAdmin, isAuthor, allowedConfigVersions, configScopeDenied }: Caller): ProfileCreateRule => {
  if (isAdmin) return { kind: 'any' };
  if (!isAuthor) return { kind: 'role' };
  if (configScopeDenied) return { kind: 'noTenant' };
  if (!isScopeRestricted(allowedConfigVersions)) return { kind: 'any' };
  const patterns = scopePatterns(allowedConfigVersions);
  const exact = scopeEntries(allowedConfigVersions).filter((entry) => !patterns.includes(entry));
  return patterns.length > 0 ? { kind: 'patterns', patterns, exact } : { kind: 'exactScope' };
};

/** Whether the rule lets the caller create any profile at all. */
export const canCreateProfiles = (rule: ProfileCreateRule): boolean => rule.kind === 'any' || rule.kind === 'patterns';

/** Whether the rule admits `name`. The server makes the final decision. */
export const ruleAllowsName = (rule: ProfileCreateRule, name: string): boolean => {
  if (rule.kind === 'any') return true;
  if (rule.kind === 'patterns') return scopeAllowsCreate(rule.patterns, name);
  return false;
};
