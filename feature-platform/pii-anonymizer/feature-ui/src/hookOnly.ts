// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The warning the Config Pairing wizard shows when its base profile is hook-only.
 *
 * A hook-only profile (`requireLambdaHook`, reported by the host's
 * `getConfigVersions`) neither checks this extension's hook arguments nor refuses
 * the hook. In both redaction modes the anonymizer's detection pass calls
 * `bedrock-runtime` directly with the hook's `model_id`, so a profile derived from a
 * hook-only base still reports itself as hook-only while each document's detection
 * calls Bedrock.
 *
 * Tokenize mode gets no warning. The profile the wizard writes there selects no
 * model: Comprehend and regex call none, and the tokenizer's `llm` method needs an
 * `llm_model_id` argument the wizard does not write, so that method is refused before
 * any model is called.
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
  choices: { tokenize: boolean },
): string | null {
  if (base?.requireLambdaHook !== true || choices.tokenize) return null;
  return (
    "This base profile is hook-only. The anonymizer's detection pass calls Amazon Bedrock directly with " +
    "the PII detection model chosen here, not through the profile's LambdaHook, and the saved profile " +
    'still reports itself as hook-only. Where IAM denies Bedrock to the extension, detection fails: under ' +
    '"Redact copy and stop" every document processed under the profile then fails, and under "Redact copy ' +
    'and continue" the original is processed with no redacted copy written.'
  );
}
