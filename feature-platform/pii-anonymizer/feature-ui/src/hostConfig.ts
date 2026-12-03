// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Reading the host's configuration results, kept free of imports so a test can run
 * it under plain `node` (see `ui-deployer/tests/test_host_config.py`).
 *
 * The host's REST API returns `getConfigVersion`'s `Custom` and `Default` as JSON
 * objects; a JSON-encoded string is still accepted, as the host UI's own readers do.
 */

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
 * A profile's effective configuration, Custom over Default, or why it cannot be
 * used as a base. A profile other than `default` stores its whole configuration as
 * Custom, so an empty Custom means the read failed, and building a pair from it
 * would save the stack's `default` settings under the pair's names.
 */
export function baseConfig(
  versionName: string,
  defaults: unknown,
  custom: unknown,
): { config: Record<string, unknown> } | { problem: string } {
  const own = awsJsonObject(custom);
  const config = { ...awsJsonObject(defaults), ...own };
  if (Object.keys(config).length === 0 || (versionName !== 'default' && Object.keys(own).length === 0)) {
    return {
      problem: `The configuration of ${versionName} could not be read, so no profile was saved.`,
    };
  }
  return { config };
}

/**
 * The preprocessing section a companion profile saves: the hook switched off and
 * emptied. The host saves a new profile on top of the stack's `default` profile, so
 * leaving the section out would keep whatever preprocessing `default` has, and a
 * companion that runs a redaction hook would redact its own redacted copy again.
 */
export const PREPROCESSING_OFF = {
  enabled: false,
  arn: null,
  featureId: '',
  onError: 'continue',
  args: [],
};

/** The companion profile's configuration: the base with its preprocessing off. */
export function companionConfig(base: Record<string, unknown>): Record<string, unknown> {
  return { ...base, preprocessing: { ...PREPROCESSING_OFF } };
}

/** The warnings an `updateConfiguration` result carries, as plain strings. */
export function saveWarnings(warnings: unknown): string[] {
  return Array.isArray(warnings)
    ? warnings.filter((w): w is string => typeof w === 'string' && w.trim() !== '')
    : [];
}
