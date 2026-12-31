// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Terms of the Korean catalog that one glossary row settles across the PII Anonymization pages,
 * read from ko.json, so a redraft that brings an older word back fails here rather than on a
 * screen (glossary.ko.csv rows redaction, companion profile, detection method and the mode names).
 *
 * - redaction is 마스킹, never 수정, which is edit;
 * - the companion profile is 동반 프로필, never 보조;
 * - detection is 탐지, never 감지;
 * - the mode names stay English, as the extension's pages and guide name them in every language.
 */
import { describe, expect, it } from 'vitest';
import en from '../en.json';
import ko from '../ko.json';

const english = en as Record<string, { defaultMessage: string }>;
const korean = ko as Record<string, { message: string }>;

const piiIds = (pattern: RegExp): string[] =>
  Object.keys(english).filter((id) => id.startsWith('extensions.piiAnonymizer.') && pattern.test(english[id].defaultMessage));

describe('the ko terms one glossary row settles', () => {
  it('calls redaction 마스킹 and never 수정 on the PII Anonymization pages', () => {
    const naming = piiIds(/\bredact/i);
    expect(naming.length).toBeGreaterThan(0);
    for (const id of naming) expect(korean[id].message, id).not.toMatch(/수정/);
    for (const id of ['extensions.piiAnonymizer.report.title', 'extensions.piiAnonymizer.app.tabReport']) {
      expect(korean[id].message, id).toBe('마스킹 보고서');
    }
    expect(korean['configSchema.preprocessing.onError.description'].message).toMatch(/PII 마스킹/);
  });

  it('calls the companion profile 동반 and never 보조', () => {
    const naming = piiIds(/companion/i);
    expect(naming.length).toBeGreaterThan(0);
    for (const id of naming) {
      expect(korean[id].message, id).toMatch(/동반/);
      expect(korean[id].message, id).not.toMatch(/보조/);
    }
  });

  it('calls detection 탐지 and never 감지', () => {
    const naming = piiIds(/detect/i);
    expect(naming.length).toBeGreaterThan(0);
    for (const id of naming) {
      expect(korean[id].message, id).toMatch(/탐지/);
      expect(korean[id].message, id).not.toMatch(/감지/);
    }
  });

  it('keeps the PII Anonymization mode names in English', () => {
    for (const id of [
      'extensions.piiAnonymizer.cell.redactContinue',
      'extensions.piiAnonymizer.cell.redactStop',
      'extensions.piiAnonymizer.mode.continueLabel',
      'extensions.piiAnonymizer.mode.stopLabel',
      'extensions.piiAnonymizer.mode.tokenizeLabel',
    ]) {
      expect(korean[id].message, id).toBe(english[id].defaultMessage);
    }
  });
});
