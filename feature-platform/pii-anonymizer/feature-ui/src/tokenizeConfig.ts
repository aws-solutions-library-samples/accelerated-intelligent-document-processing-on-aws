// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The tokenize-and-restore profile the Config Pairing wizard builds from a base.
 *
 * One profile, no companion: the base plus the tokenizer at its three hook points
 * (preprocessing, ocr.postHook first, postprocessing), each with onError: fail, the
 * value_protection section naming it for review, Pipeline mode and Textract OCR. The
 * full rules a profile must meet are in docs/extensions/pii-anonymizer.md; the
 * tokenizer's preprocessing check refuses any document whose profile breaks the
 * protection rules. It does not check value_protection, whose absence only withholds
 * real values from reviewers.
 *
 * Plain node runs this file (`ui-deployer/tests/test_tokenize_config.py`), so its only import names
 * its file with the `.ts` extension and holds erasable TypeScript only. What it tells the admin it
 * returns as a message and its values (`Worded`), or throws as a `WordedError`; the view words it
 * in the UI's language.
 */
import { defineMessages, WordedError, type MessageDescriptor, type NoMessageValues } from './i18n.generated.ts';

const messages = defineMessages<{
  patternsNotList: NoMessageValues;
  patternNeedsName: { readonly label: string };
  patternNoText: { readonly label: string };
  patternTooLong: { readonly label: string };
  patternEntityType: { readonly label: string };
  patternNested: { readonly label: string };
  patternEmpty: { readonly label: string };
  patternNoCompile: { readonly label: string; readonly reason: string };
  tokenizeLlmNeedsModel: NoMessageValues;
  tokenizeBlueprintMode: NoMessageValues;
  tokenizeOcrBackend: { readonly backend: string };
  tokenizeOtherHooks: { readonly count: number };
  tokenizeTextOnlyImages: NoMessageValues;
  tokenizePostprocessingReplaced: { readonly hook: string };
  tokenizePreprocessingReplaced: { readonly hook: string };
}>({
  patternsNotList: {
    id: 'extensions.piiAnonymizer.pattern.notList',
    defaultMessage: 'Custom patterns must be a JSON list.',
    description: 'Error under the Custom regex patterns text area when its text is not a JSON list.',
  },
  patternNeedsName: {
    id: 'extensions.piiAnonymizer.pattern.needsName',
    defaultMessage: 'Pattern {label} needs a name.',
    description:
      'Error under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as "member_id", or its position, such as #2. Keep it as it is.',
  },
  patternNoText: {
    id: 'extensions.piiAnonymizer.pattern.noText',
    defaultMessage: 'Pattern {label} has no pattern text.',
    description:
      'Error under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as "member_id", or its position, such as #2. Keep it as it is.',
  },
  patternTooLong: {
    id: 'extensions.piiAnonymizer.pattern.tooLong',
    defaultMessage: 'Pattern {label} is longer than 500 characters.',
    description:
      'Error under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as "member_id", or its position, such as #2. Keep it as it is.',
  },
  patternEntityType: {
    id: 'extensions.piiAnonymizer.pattern.entityType',
    defaultMessage: 'Pattern {label}: entityType must be upper-case letters, digits and underscores.',
    description:
      'Error under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as "member_id", or its position, such as #2. Keep it as it is. Keep entityType as written: it is a key of the JSON list.',
  },
  patternNested: {
    id: 'extensions.piiAnonymizer.pattern.nested',
    defaultMessage: 'Pattern {label} nests a quantifier inside a quantified group, which can backtrack catastrophically.',
    description:
      'Error under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as "member_id", or its position, such as #2. Keep it as it is. Quantifier and backtrack are regular expression terms.',
  },
  patternEmpty: {
    id: 'extensions.piiAnonymizer.pattern.empty',
    defaultMessage: 'Pattern {label} matches the empty string.',
    description:
      'Error under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as "member_id", or its position, such as #2. Keep it as it is.',
  },
  patternNoCompile: {
    id: 'extensions.piiAnonymizer.pattern.noCompile',
    defaultMessage:
      "Pattern {label} does not compile in the browser ({reason}). The tokenizer's engine may still accept it; it checks the pattern again when a document is processed.",
    description:
      "Warning under the Custom regex patterns text area. {label} identifies the pattern: its name in straight quotes, such as \"member_id\", or its position, such as #2. {reason} is the browser's own error text for the pattern, in English; keep it as it is.",
  },
  tokenizeLlmNeedsModel: {
    id: 'extensions.piiAnonymizer.tokenize.llmNeedsModel',
    defaultMessage: 'The LLM detection method needs a model.',
    description: 'Error of the Config Pairing form (tokenize mode) when the LLM detection method is selected and no model is chosen. LLM means large language model.',
  },
  tokenizeBlueprintMode: {
    id: 'extensions.piiAnonymizer.tokenize.blueprintMode',
    defaultMessage: 'The base runs in Blueprint mode; this profile runs in Pipeline mode.',
    description:
      'Warning in the green result box after a tokenize profile was saved. Blueprint mode and Pipeline mode are modes of the web UI; use the names the web UI shows for them.',
  },
  tokenizeOcrBackend: {
    id: 'extensions.piiAnonymizer.tokenize.ocrBackend',
    defaultMessage: 'The base uses the {backend} OCR backend; this profile uses Textract.',
    description:
      'Warning in the green result box after a tokenize profile was saved. {backend} is the name of an OCR engine setting, such as bda; keep it as it is. Keep Textract as written (an AWS service name). OCR means optical character recognition.',
  },
  tokenizeOtherHooks: {
    id: 'extensions.piiAnonymizer.tokenize.otherHooks',
    defaultMessage:
      '{count, plural, one {The base has # other post-OCR hook. It is kept and runs after the tokenizer, so it sees tokens only.} other {The base has # other post-OCR hooks. They are kept and run after the tokenizer, so they see tokens only.}}',
    description:
      'Warning in the green result box after a tokenize profile was saved. {count} is how many other hooks run after OCR, at least 1. A hook is a function that runs at a step of document processing.',
  },
  tokenizeTextOnlyImages: {
    id: 'extensions.piiAnonymizer.tokenize.textOnlyImages',
    defaultMessage:
      "Page images are placeholders in text-only mode, so classification is set to send text only. Remove '{'DOCUMENT_IMAGE'}' from the extraction and confidence prompts too, or they send the placeholder image.",
    description:
      'Warning in the green result box after a tokenize profile was saved in text-only image mode. Keep {DOCUMENT_IMAGE} as written, including the braces: it is a placeholder name inside prompts.',
  },
  tokenizePostprocessingReplaced: {
    id: 'extensions.piiAnonymizer.tokenize.postprocessingReplaced',
    defaultMessage: "The base's postprocessing hook ({hook}) is replaced by the tokenizer.",
    description:
      "Warning in the green result box after a tokenize profile was saved. {hook} is the name or the ARN of the base profile's postprocessing hook; keep it as it is. A hook is a function that runs at a step of document processing.",
  },
  tokenizePreprocessingReplaced: {
    id: 'extensions.piiAnonymizer.tokenize.preprocessingReplaced',
    defaultMessage: "The base's preprocessing hook ({hook}) is replaced by the tokenizer.",
    description:
      "Warning in the green result box after a tokenize profile was saved. {hook} is the name or the ARN of the base profile's preprocessing hook; keep it as it is. A hook is a function that runs at a step of document processing.",
  },
});

/** A message of this file with its values, worded where it is shown. */
export interface Worded {
  message: MessageDescriptor<never>;
  values?: Record<string, string | number>;
}

export const TOKENIZE_FEATURE_ID = 'pii-anonymizer';

/** A Lambda ARN without a version or alias qualifier. */
const unqualified = (arn: unknown): string => String(arn ?? '').split(':').slice(0, 7).join(':');

/**
 * Whether a hook entry invokes this tokenizer, by its ARN as the tokenizer's own
 * preprocessing check decides it (`_is_tokenizer`): featureId is configuration any
 * entry can carry, so the redaction hook's entry, which shares it, is a foreign hook.
 */
const isTokenizer = (hook: Json | undefined, tokenizerArn: string): boolean =>
  !!hook?.arn && unqualified(hook.arn) === unqualified(tokenizerArn);

export interface TokenizeOptions {
  methods: string[];
  imageMode: 'text_only' | 'masked';
  customPatterns: string;
  /** Bedrock model for the `llm` method; the tokenizer refuses `llm` without one. */
  llmModelId?: string;
}

type Json = Record<string, unknown>;

const NESTED_QUANTIFIER = /\((?:[^()\\]|\\.)*(?:[*+]|\{\d*,\d*\})(?:[^()\\]|\\.)*\)\s*(?:[*+]|\{\d*,\d*\})/;

/**
 * Problems with the custom patterns text, checked in the browser: JSON shape, names,
 * length, entity type and the nested-quantifier rule. These block saving. Whether a
 * pattern compiles is not among them: the tokenizer's engine accepts syntax that
 * JavaScript does not (inline flags, `(?P=name)`, POSIX classes), so that is a
 * warning from customPatternWarnings, and the tokenizer checks every pattern again,
 * with timing probes, where it runs.
 */
export function customPatternProblems(text: string): Worded[] {
  return checkCustomPatterns(text).problems;
}

/** What the browser could not confirm about the custom patterns; saving is allowed. */
export function customPatternWarnings(text: string): Worded[] {
  return checkCustomPatterns(text).warnings;
}

function checkCustomPatterns(text: string): { problems: Worded[]; warnings: Worded[] } {
  const warnings: Worded[] = [];
  if (!text.trim()) return { problems: [], warnings };
  let specs: unknown;
  try {
    specs = JSON.parse(text);
  } catch {
    return { problems: [{ message: messages.patternsNotList }], warnings };
  }
  if (!Array.isArray(specs)) return { problems: [{ message: messages.patternsNotList }], warnings };
  const problems: Worded[] = [];
  specs.forEach((spec, i) => {
    const s = spec as { name?: unknown; pattern?: unknown; entityType?: unknown };
    // The label is the pattern's own name or its position: data, passed as a value.
    const label = typeof s?.name === 'string' && s.name ? `"${s.name}"` : `#${i + 1}`;
    if (typeof s?.name !== 'string' || !s.name.trim()) problems.push({ message: messages.patternNeedsName, values: { label } });
    if (typeof s?.pattern !== 'string' || !s.pattern) {
      problems.push({ message: messages.patternNoText, values: { label } });
      return;
    }
    if (s.pattern.length > 500) problems.push({ message: messages.patternTooLong, values: { label } });
    if (s.entityType !== undefined && !/^[A-Z][A-Z0-9_]{0,39}$/.test(String(s.entityType))) {
      problems.push({ message: messages.patternEntityType, values: { label } });
    }
    if (NESTED_QUANTIFIER.test(s.pattern)) {
      problems.push({ message: messages.patternNested, values: { label } });
    }
    try {
      // Python's named-group syntax is (?P<name>...); JavaScript's is (?<name>...).
      const re = new RegExp(s.pattern.replace(/\(\?P</g, '(?<'));
      if (re.test('') && ''.match(re)?.[0] === '') problems.push({ message: messages.patternEmpty, values: { label } });
    } catch (e) {
      // The reason is the browser's own text, shown as it came.
      warnings.push({ message: messages.patternNoCompile, values: { label, reason: (e as Error).message } });
    }
  });
  return { problems, warnings };
}

/**
 * Whether a configuration selects Blueprint mode. The flag is `use_aws_blueprints`;
 * `use_bda` is its former name, which a profile saved before the rename still carries.
 * The new name wins when both are present, as it does in the configuration migration.
 */
export function usesAwsBlueprints(config: Json): boolean {
  const value = 'use_aws_blueprints' in config ? config.use_aws_blueprints : config.use_bda;
  return value === true || String(value).toLowerCase() === 'true';
}

/** The profile, and what the wizard changed in the base that the admin should know. */
export function tokenizeProfile(base: Json, tokenizerArn: string, opts: TokenizeOptions): { config: Json; warnings: Worded[] } {
  if (opts.methods.includes('llm') && !String(opts.llmModelId ?? '').trim()) {
    throw new WordedError(messages.tokenizeLlmNeedsModel);
  }
  const warnings: Worded[] = [];
  const hook = { arn: tokenizerArn, featureId: TOKENIZE_FEATURE_ID, onError: 'fail' };
  const ocr = { ...((base.ocr as Json | undefined) ?? {}) };

  if (usesAwsBlueprints(base)) warnings.push({ message: messages.tokenizeBlueprintMode });
  const backend = String(ocr.backend ?? 'textract');
  if (backend !== 'textract') warnings.push({ message: messages.tokenizeOcrBackend, values: { backend } });
  ocr.backend = 'textract';

  const otherOcrHooks = ((ocr.postHook as Json[] | undefined) ?? []).filter((h) => !isTokenizer(h, tokenizerArn));
  if (otherOcrHooks.length > 0) {
    warnings.push({ message: messages.tokenizeOtherHooks, values: { count: otherOcrHooks.length } });
  }
  const args = [
    { key: 'detection_methods', value: opts.methods.join(',') },
    { key: 'image_mode', value: opts.imageMode },
    // The tokenizer refuses custom patterns when regex is not among the methods.
    ...(opts.methods.includes('regex') && opts.customPatterns.trim()
      ? [{ key: 'custom_patterns', value: opts.customPatterns.trim() }]
      : []),
    // The tokenizer refuses the llm method without a model, and every hook here is
    // onError: fail, so a profile without one would fail every document.
    ...(opts.methods.includes('llm') ? [{ key: 'llm_model_id', value: String(opts.llmModelId ?? '').trim() }] : []),
  ];
  // The dispatcher runs post-OCR hooks by (order, featureId), not list position, with
  // a missing order counting as 100, so the tokenizer takes an order below every
  // other hook's: a hook at order 0 named "audit-export" would otherwise run first
  // and read untokenized text.
  const orders = otherOcrHooks.map((h) => {
    const n = Number(h?.order ?? 100);
    return Number.isFinite(n) ? Math.trunc(n) : 100;
  });
  const order = Math.min(0, ...orders.map((n) => n - 1));
  ocr.postHook = [{ ...hook, order, enabled: true, args }, ...otherOcrHooks];

  // Both modes: reviewers see the tokenized page image in text-only mode too, and
  // its signatures and photos are covered only where Textract reports them.
  {
    const features = ((ocr.features as { name: string }[] | undefined) ?? []).filter(Boolean);
    const names = new Set(features.map((f) => f.name));
    for (const needed of ['LAYOUT', 'SIGNATURES']) if (!names.has(needed)) features.push({ name: needed });
    ocr.features = features;
  }

  if (opts.imageMode === 'text_only') {
    // Models would see only the placeholder image. Classification drops it through
    // its modality setting; the other prompts belong to the admin.
    const classification = { ...((base.classification as Json | undefined) ?? {}) };
    classification.modality = { ...((classification.modality as Json | undefined) ?? {}), images: false };
    base = { ...base, classification };
    warnings.push({ message: messages.tokenizeTextOnlyImages });
  }

  const previousPost = base.postprocessing as Json | undefined;
  if (previousPost?.enabled && previousPost?.arn && !isTokenizer(previousPost, tokenizerArn)) {
    warnings.push({ message: messages.tokenizePostprocessingReplaced, values: { hook: String(previousPost.featureId || previousPost.arn) } });
  }
  const previousPre = base.preprocessing as Json | undefined;
  if (previousPre?.enabled && previousPre?.arn && !isTokenizer(previousPre, tokenizerArn)) {
    warnings.push({ message: messages.tokenizePreprocessingReplaced, values: { hook: String(previousPre.featureId || previousPre.arn) } });
  }

  // Drop the former flag name so it cannot disagree with the current one.
  const { use_bda: _formerFlag, ...rest } = base;
  return {
    config: {
      ...rest,
      use_aws_blueprints: false,
      preprocessing: { enabled: true, ...hook, args: [] },
      ocr,
      postprocessing: { enabled: true, ...hook, args: [] },
      value_protection: { enabled: true, arn: tokenizerArn, featureId: TOKENIZE_FEATURE_ID },
    },
    warnings,
  };
}
