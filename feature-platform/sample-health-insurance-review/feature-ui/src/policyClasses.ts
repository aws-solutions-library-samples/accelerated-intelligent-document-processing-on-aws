// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Reading policy classes out of a `getConfigVersion` result, kept free of imports
 * so a test can run it under plain `node` (see `ui-deployer/tests/test_policy_classes.py`).
 *
 * The host's REST API returns `Custom` and `Default` as JSON objects; a
 * JSON-encoded string is still accepted, as the host UI's own readers do.
 */

export interface PolicyRule {
  name: string;
  description?: string;
}

export interface PolicyClass {
  policyType: string;
  description?: string;
  rules: PolicyRule[];
}

/** An AWSJSON field as an object: parsed when it is a string, empty when unreadable. */
export function awsJsonObject(value: unknown): Record<string, unknown> {
  let parsed: unknown = value;
  if (typeof value === 'string') {
    try {
      parsed = JSON.parse(value);
    } catch {
      return {};
    }
  }
  return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
    ? (parsed as Record<string, unknown>)
    : {};
}

/**
 * The policy classes a `getConfigVersion` result holds: Custom's when it has
 * `policy_classes`, else Default's. A result with `success: false` throws its
 * message, so a refusal is shown rather than read as "no rules yet".
 */
export function policyClassesFrom(result: unknown): PolicyClass[] {
  const r = awsJsonObject(result);
  if (r.success === false) {
    const error = awsJsonObject(r.error);
    throw new Error(
      typeof error.message === 'string' && error.message
        ? error.message
        : 'Could not read the configuration profile.',
    );
  }
  const custom = awsJsonObject(r.Custom);
  const source = 'policy_classes' in custom ? custom : awsJsonObject(r.Default);
  const policyClasses = source.policy_classes;
  if (!Array.isArray(policyClasses)) return [];
  return policyClasses.map((pc) => {
    const entry = awsJsonObject(pc);
    const policyType =
      (typeof entry['x-aws-idp-policy-type'] === 'string' && entry['x-aws-idp-policy-type']) ||
      (typeof entry.$id === 'string' && entry.$id) ||
      'unknown';
    const ruleProps = awsJsonObject(entry.rule_properties);
    const rules: PolicyRule[] = Object.entries(ruleProps).map(([name, def]) => {
      const description = awsJsonObject(def).description;
      return { name, description: typeof description === 'string' ? description : undefined };
    });
    return {
      policyType,
      description: typeof entry.description === 'string' ? entry.description : undefined,
      rules,
    };
  });
}
