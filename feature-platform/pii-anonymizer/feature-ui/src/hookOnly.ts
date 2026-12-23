// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The warning the Config Pairing wizard shows when its base profile is hook-only.
 *
 * A hook-only profile (`requireLambdaHook`, reported by the host's
 * `getConfigVersions`) neither checks this extension's hook arguments nor refuses
 * the hook. The anonymizer's detection pass, and the tokenizer's `llm` method, call
 * `bedrock-runtime` directly, so a profile derived from a hook-only base still
 * reports itself as hook-only while each document's detection calls Bedrock.
 *
 * No imports, so `ui-deployer/tests/test_hook_only_warning.py` runs it under node.
 */

export const HOOK_ONLY_DOCS_URL =
  'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/lambda-hook-inference/#features-turned-off-while-the-active-profile-is-hook-only';

export interface HookOnlyFlag {
  requireLambdaHook?: boolean | null;
}

/** The warning for this base and these wizard choices, or null when none applies. */
export function hookOnlyBaseWarning(
  base: HookOnlyFlag | null | undefined,
  choices: { tokenize: boolean; methods: string[] },
): string | null {
  if (base?.requireLambdaHook !== true) return null;
  if (choices.tokenize) {
    // Comprehend and regex detection call no model; only the llm method does.
    if (!choices.methods.includes('llm')) return null;
    return (
      'This base profile is hook-only. With the LLM detection method the tokenizer calls Amazon Bedrock ' +
      "directly, not through the profile's LambdaHook, and the saved profile still reports itself as " +
      'hook-only. Where IAM denies Bedrock to the extension, detection fails, and so does every document ' +
      'processed under the profile.'
    );
  }
  return (
    'This base profile is hook-only. The anonymizer\'s detection pass calls Amazon Bedrock directly with ' +
    "the PII detection model chosen here, not through the profile's LambdaHook, and the saved profile " +
    'still reports itself as hook-only. Where IAM denies Bedrock to the extension, detection fails; under ' +
    '"Redact copy and stop" every document processed under the profile then fails.'
  );
}
