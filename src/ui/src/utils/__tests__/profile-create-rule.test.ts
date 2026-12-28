// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Who the UI offers profile creation to (#2366). The cases are those of
 * `lib/idp_common_pkg/tests/unit/config/test_profile_create_rule.py`, the server's
 * rule, apart from the Admin-only names the server alone refuses.
 */

import { describe, expect, it } from 'vitest';

import { scopeAllowsCreate, scopePatterns } from '../config-scope';
import { canCreateProfiles, profileCreateRule, ruleAllowsName } from '../profile-create-rule';

const author = (allowedConfigVersions: string[] | null) => ({ isAdmin: false, isAuthor: true, allowedConfigVersions });

describe('scopeAllowsCreate', () => {
  it.each([
    [null, 'claims-auto', true],
    [[], 'claims-auto', true],
    [['claims-*'], 'claims-auto', true],
    [['uc?-prod'], 'uc1-prod', true],
    [['lending', 'claims-*'], 'claims-auto', true],
    [['claims-*'], 'lending-auto', false],
    [['claims-*'], 'Claims-auto', false],
    [['claims-auto'], 'claims-auto', false],
    [['lending'], 'claims-auto', false],
  ])('scope %j, name %s -> %s', (scope, name, allowed) => {
    expect(scopeAllowsCreate(scope, name)).toBe(allowed);
  });

  it('lists only the pattern entries', () => {
    expect(scopePatterns([' claims-* ', 'lending', 'uc?'])).toEqual(['claims-*', 'uc?']);
  });
});

describe('profileCreateRule', () => {
  it('lets an Admin create any name, whatever the scope says', () => {
    const rule = profileCreateRule({ isAdmin: true, isAuthor: false, allowedConfigVersions: ['x'] });
    expect(rule).toEqual({ kind: 'any' });
    expect(ruleAllowsName(rule, 'anything')).toBe(true);
  });

  it('lets an unscoped Author create any name', () => {
    expect(profileCreateRule(author(null))).toEqual({ kind: 'any' });
  });

  it('limits a pattern-scoped Author to their patterns', () => {
    const rule = profileCreateRule(author(['claims-*', 'lending']));
    expect(rule).toEqual({ kind: 'patterns', patterns: ['claims-*'], exact: ['lending'] });
    expect(ruleAllowsName(rule, 'claims-auto')).toBe(true);
    expect(ruleAllowsName(rule, 'lending')).toBe(false);
  });

  it('gives an Author scoped to exact names nothing to create', () => {
    const rule = profileCreateRule(author(['lending']));
    expect(rule).toEqual({ kind: 'exactScope' });
    expect(canCreateProfiles(rule)).toBe(false);
  });

  it('gives an Author the server resolves to no profile nothing to create, though the stored scope is empty', () => {
    // TenantIsolationMode=Strict, or an external tenant grant (#2992): the server's
    // rule then refuses every name, `[STRICT_UNSCOPED_DENY]` in the Python cases.
    const rule = profileCreateRule({ ...author(null), configScopeDenied: true });
    expect(rule).toEqual({ kind: 'noTenant' });
    expect(canCreateProfiles(rule)).toBe(false);
    expect(ruleAllowsName(rule, 'claims-auto')).toBe(false);
    // An Admin is never denied, and a scoped Author the server denies creates nothing either.
    expect(profileCreateRule({ isAdmin: true, isAuthor: true, allowedConfigVersions: null, configScopeDenied: true })).toEqual({
      kind: 'any',
    });
    expect(profileCreateRule({ ...author(['claims-*']), configScopeDenied: true })).toEqual({ kind: 'noTenant' });
  });

  it('gives a role that cannot write configuration nothing to create', () => {
    const rule = profileCreateRule({ isAdmin: false, isAuthor: false, allowedConfigVersions: null });
    expect(rule).toEqual({ kind: 'role' });
    expect(canCreateProfiles(rule)).toBe(false);
  });
});
