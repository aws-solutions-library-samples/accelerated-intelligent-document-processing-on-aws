// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The tokenize-and-restore profile the Config Pairing wizard builds from a base.
 *
 * One profile, no companion: the base plus the tokenizer at its three hook points
 * (preprocessing, ocr.postHook first, postprocessing), each with onError: fail, the
 * value_protection section naming it for review, Pipeline mode and Textract OCR. The
 * full rules a profile must meet are in docs/extensions/pii-anonymizer.md; the
 * tokenizer's preprocessing check refuses any document whose profile breaks them.
 */

export const TOKENIZE_FEATURE_ID = 'pii-anonymizer';

export interface TokenizeOptions {
  methods: string[];
  imageMode: 'text_only' | 'masked';
  customPatterns: string;
}

type Json = Record<string, unknown>;

const NESTED_QUANTIFIER = /\((?:[^()\\]|\\.)*(?:[*+]|\{\d*,\d*\})(?:[^()\\]|\\.)*\)\s*(?:[*+]|\{\d*,\d*\})/;

/**
 * Problems with the custom patterns text, checked in the browser: JSON shape, each
 * pattern compiling, and the nested-quantifier rule. The tokenizer repeats these and
 * adds timing probes on adversarial input, which only its regex engine can run.
 */
export function customPatternProblems(text: string): string[] {
  if (!text.trim()) return [];
  let specs: unknown;
  try {
    specs = JSON.parse(text);
  } catch {
    return ['Custom patterns must be a JSON list.'];
  }
  if (!Array.isArray(specs)) return ['Custom patterns must be a JSON list.'];
  const problems: string[] = [];
  specs.forEach((spec, i) => {
    const s = spec as { name?: unknown; pattern?: unknown; entityType?: unknown };
    const label = typeof s?.name === 'string' && s.name ? `"${s.name}"` : `#${i + 1}`;
    if (typeof s?.name !== 'string' || !s.name.trim()) problems.push(`Pattern ${label} needs a name.`);
    if (typeof s?.pattern !== 'string' || !s.pattern) {
      problems.push(`Pattern ${label} has no pattern text.`);
      return;
    }
    if (s.pattern.length > 500) problems.push(`Pattern ${label} is longer than 500 characters.`);
    if (s.entityType !== undefined && !/^[A-Z][A-Z0-9_]{0,39}$/.test(String(s.entityType))) {
      problems.push(`Pattern ${label}: entityType must be upper-case letters, digits and underscores.`);
    }
    if (NESTED_QUANTIFIER.test(s.pattern)) {
      problems.push(`Pattern ${label} nests a quantifier inside a quantified group, which can backtrack catastrophically.`);
    }
    try {
      // Python's named-group syntax is (?P<name>...); JavaScript's is (?<name>...).
      const re = new RegExp(s.pattern.replace(/\(\?P</g, '(?<'));
      if (re.test('') && ''.match(re)?.[0] === '') problems.push(`Pattern ${label} matches the empty string.`);
    } catch (e) {
      problems.push(`Pattern ${label} does not compile: ${(e as Error).message}`);
    }
  });
  return problems;
}

/** The profile, and what the wizard changed in the base that the admin should know. */
export function tokenizeProfile(base: Json, tokenizerArn: string, opts: TokenizeOptions): { config: Json; warnings: string[] } {
  const warnings: string[] = [];
  const hook = { arn: tokenizerArn, featureId: TOKENIZE_FEATURE_ID, onError: 'fail' };
  const ocr = { ...((base.ocr as Json | undefined) ?? {}) };

  if (base.use_bda === true) warnings.push('The base runs in BDA mode; this profile runs in Pipeline mode.');
  const backend = String(ocr.backend ?? 'textract');
  if (backend !== 'textract') warnings.push(`The base uses the ${backend} OCR backend; this profile uses Textract.`);
  ocr.backend = 'textract';

  const otherOcrHooks = ((ocr.postHook as Json[] | undefined) ?? []).filter((h) => h?.featureId !== TOKENIZE_FEATURE_ID);
  if (otherOcrHooks.length > 0) {
    warnings.push(
      `The base has ${otherOcrHooks.length} other post-OCR hook(s). They are kept and run after the tokenizer, so they see tokens only.`,
    );
  }
  const args = [
    { key: 'detection_methods', value: opts.methods.join(',') },
    { key: 'image_mode', value: opts.imageMode },
    // The tokenizer refuses custom patterns when regex is not among the methods.
    ...(opts.methods.includes('regex') && opts.customPatterns.trim()
      ? [{ key: 'custom_patterns', value: opts.customPatterns.trim() }]
      : []),
  ];
  ocr.postHook = [{ ...hook, order: 0, enabled: true, args }, ...otherOcrHooks];

  if (opts.imageMode === 'masked') {
    const features = ((ocr.features as { name: string }[] | undefined) ?? []).filter(Boolean);
    const names = new Set(features.map((f) => f.name));
    for (const needed of ['LAYOUT', 'SIGNATURES']) if (!names.has(needed)) features.push({ name: needed });
    ocr.features = features;
  }

  const previousPost = base.postprocessing as Json | undefined;
  if (previousPost?.enabled && previousPost?.arn && previousPost.featureId !== TOKENIZE_FEATURE_ID) {
    warnings.push(`The base's postprocessing hook (${String(previousPost.featureId || previousPost.arn)}) is replaced by the tokenizer.`);
  }
  const previousPre = base.preprocessing as Json | undefined;
  if (previousPre?.enabled && previousPre?.arn && previousPre.arn !== tokenizerArn) {
    warnings.push(`The base's preprocessing hook (${String(previousPre.featureId || previousPre.arn)}) is replaced by the tokenizer.`);
  }

  return {
    config: {
      ...base,
      use_bda: false,
      preprocessing: { enabled: true, ...hook, args: [] },
      ocr,
      postprocessing: { enabled: true, ...hook, args: [] },
      value_protection: { enabled: true, arn: tokenizerArn, featureId: TOKENIZE_FEATURE_ID },
    },
    warnings,
  };
}
