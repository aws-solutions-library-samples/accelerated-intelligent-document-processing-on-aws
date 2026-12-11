// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The companion profile's configuration, kept free of imports so a test can run it
 * under plain `node` (see `ui-deployer/tests/test_companion_config.py`).
 */

/**
 * The preprocessing section a companion profile saves: the hook switched off and
 * emptied. The host saves a new profile on top of the stack's `default` profile, so
 * leaving the section out would keep whatever preprocessing hook `default` has, and
 * the redacted copy would run through that hook under `default`'s error policy.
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
