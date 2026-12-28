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
 */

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
export function customPatternProblems(text: string): string[] {
  return checkCustomPatterns(text).problems;
}

/** What the browser could not confirm about the custom patterns; saving is allowed. */
export function customPatternWarnings(text: string): string[] {
  return checkCustomPatterns(text).warnings;
}

function checkCustomPatterns(text: string): { problems: string[]; warnings: string[] } {
  const warnings: string[] = [];
  if (!text.trim()) return { problems: [], warnings };
  let specs: unknown;
  try {
    specs = JSON.parse(text);
  } catch {
    return { problems: ['Custom patterns must be a JSON list.'], warnings };
  }
  if (!Array.isArray(specs)) return { problems: ['Custom patterns must be a JSON list.'], warnings };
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
      warnings.push(
        `Pattern ${label} does not compile in the browser (${(e as Error).message}). The tokenizer's engine may still accept it; it checks the pattern again when a document is processed.`,
      );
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
export function tokenizeProfile(base: Json, tokenizerArn: string, opts: TokenizeOptions): { config: Json; warnings: string[] } {
  if (opts.methods.includes('llm') && !String(opts.llmModelId ?? '').trim()) {
    throw new Error('The LLM detection method needs a model.');
  }
  const warnings: string[] = [];
  const hook = { arn: tokenizerArn, featureId: TOKENIZE_FEATURE_ID, onError: 'fail' };
  const ocr = { ...((base.ocr as Json | undefined) ?? {}) };

  if (usesAwsBlueprints(base)) warnings.push('The base runs in Blueprint mode; this profile runs in Pipeline mode.');
  const backend = String(ocr.backend ?? 'textract');
  if (backend !== 'textract') warnings.push(`The base uses the ${backend} OCR backend; this profile uses Textract.`);
  ocr.backend = 'textract';

  const otherOcrHooks = ((ocr.postHook as Json[] | undefined) ?? []).filter((h) => !isTokenizer(h, tokenizerArn));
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
    warnings.push(
      'Page images are placeholders in text-only mode, so classification is set to send text only. Remove {DOCUMENT_IMAGE} from the extraction and confidence prompts too, or they send the placeholder image.',
    );
  }

  const previousPost = base.postprocessing as Json | undefined;
  if (previousPost?.enabled && previousPost?.arn && !isTokenizer(previousPost, tokenizerArn)) {
    warnings.push(`The base's postprocessing hook (${String(previousPost.featureId || previousPost.arn)}) is replaced by the tokenizer.`);
  }
  const previousPre = base.preprocessing as Json | undefined;
  if (previousPre?.enabled && previousPre?.arn && !isTokenizer(previousPre, tokenizerArn)) {
    warnings.push(`The base's preprocessing hook (${String(previousPre.featureId || previousPre.arn)}) is replaced by the tokenizer.`);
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
