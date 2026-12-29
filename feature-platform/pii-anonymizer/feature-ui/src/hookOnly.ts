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
 * In tokenize mode the warning applies only when the LLM detection method is
 * chosen: Comprehend and regex call no model, while the tokenizer's `llm` method
 * calls `bedrock-runtime` directly with the `llm_model_id` the wizard writes, and
 * every tokenizer hook runs with `onError: fail`.
 *
 * Plain node runs this file (`ui-deployer/tests/test_hook_only_warning.py`), so its only import
 * names its file with the `.ts` extension and holds erasable TypeScript only. It returns the
 * warning's message; the view words it in the UI's language.
 */
import { defineMessages, type MessageDescriptor, type NoMessageValues } from './i18n.generated.ts';

export const HOOK_ONLY_DOCS_URL =
  'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/lambda-hook-inference/#features-turned-off-while-the-active-profile-is-hook-only';

const messages = defineMessages<{
  hookOnlyTokenize: NoMessageValues;
  hookOnlyRedact: NoMessageValues;
}>({
  hookOnlyTokenize: {
    id: 'extensions.piiAnonymizer.hookOnly.tokenize',
    defaultMessage:
      "This base profile is hook-only. The tokenizer's LLM detection method calls Amazon Bedrock directly with the model chosen here, not through the profile's LambdaHook, and the saved profile still reports itself as hook-only. Where IAM denies Bedrock to the extension, detection fails, and because the tokenizer's hooks stop the run on an error, every document processed under the profile then fails.",
    description:
      'Warning in the Config Pairing form (tokenize mode) when the chosen base profile is hook-only and the LLM detection method is selected. Keep Amazon Bedrock, IAM and LambdaHook as written. LLM means large language model.',
  },
  hookOnlyRedact: {
    id: 'extensions.piiAnonymizer.hookOnly.redact',
    defaultMessage:
      "This base profile is hook-only. The anonymizer's detection pass calls Amazon Bedrock directly with the PII detection model chosen here, not through the profile's LambdaHook, and the saved profile still reports itself as hook-only. Where IAM denies Bedrock to the extension, detection fails: under \"Redact copy and stop\" every document processed under the profile then fails, and under \"Redact copy and continue\" the original is processed with no redacted copy written.",
    description:
      "Warning in the Config Pairing form (redaction modes) when the chosen base profile is hook-only. Keep Amazon Bedrock, IAM and LambdaHook as written. The two quoted names are the labels of the options Redact copy and stop and Redact copy and continue of the Mode drop-down: write them exactly as those labels. PII means personally identifiable information.",
  },
});

export interface HookOnlyFlag {
  requireLambdaHook?: boolean | null;
}

/** The warning's message (it has no values). */
export interface HookOnlyWarning {
  message: MessageDescriptor<NoMessageValues>;
}

/** The warning for this base and these wizard choices, or null when none applies. */
export function hookOnlyBaseWarning(
  base: HookOnlyFlag | null | undefined,
  choices: { tokenize: boolean; methods?: string[] },
): HookOnlyWarning | null {
  if (base?.requireLambdaHook !== true) return null;
  if (choices.tokenize) {
    if (!(choices.methods ?? []).includes('llm')) return null;
    return { message: messages.hookOnlyTokenize };
  }
  return { message: messages.hookOnlyRedact };
}
