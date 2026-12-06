// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Who is shown the Rules Discovery tab.
 *
 * The tab lists the host's discovery jobs when it opens (`listDiscoveryJobs`) and starts
 * one (`uploadDiscoveryDocument`), and the host admits both to these groups only
 * (`scripts/api_rbac_expectations.yaml`; asserted by
 * `scripts/tests/test_health_insurance_review_discovery_tab.py`). Anyone else would see
 * the read refused, so the tab is not offered to them. Not a security boundary: the host
 * API enforces both operations.
 *
 * Self-contained on purpose (no imports), so the test can run it under Node directly.
 */
export const RULES_DISCOVERY_GROUPS: readonly string[] = ['Admin', 'Author'];

/** The `cognito:groups` claim of a Cognito ID token, or none when it cannot be read. */
export function groupsFromIdToken(idToken: string): string[] {
  const payload = idToken.split('.')[1];
  if (!payload) return [];
  try {
    const base64 = payload.replace(/-/g, '+').replace(/_/g, '/');
    const padded = base64 + '='.repeat((4 - (base64.length % 4)) % 4);
    const claims = JSON.parse(atob(padded)) as Record<string, unknown>;
    const groups = claims['cognito:groups'];
    return Array.isArray(groups) ? groups.filter((g): g is string => typeof g === 'string') : [];
  } catch {
    return [];
  }
}

/** Whether a user in `groups` may use Rules Discovery: any one of its groups will do. */
export function canUseRulesDiscovery(groups: readonly string[]): boolean {
  return groups.some((g) => RULES_DISCOVERY_GROUPS.includes(g));
}
