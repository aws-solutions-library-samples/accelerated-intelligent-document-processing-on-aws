// @vitest-environment node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The configuration editor's schema text is catalogued and translated (issue #3061).
 *
 * The editor's labels, section headings, help text and option names come from the
 * configuration schema in `patterns/unified/template.yaml`, not from the UI's source, so
 * the message extraction never saw them and a French user read them in English while the
 * catalog reported every message translated. They are now written into
 * `config-schema-messages.generated.ts` by `make ui-i18n-config-schema`; the first test
 * here is what makes a setting added to the schema without re-running it fail CI rather
 * than show English.
 */

import { readFileSync } from 'node:fs';
import { IntlMessageFormat } from 'intl-messageformat';
import { describe, expect, it } from 'vitest';
import { createIntl } from 'react-intl';

import { OUTPUT, readConfigSchema, renderModule, schemaMessages } from '../../../../scripts/i18n/config-schema-messages.mjs';
import { collectSchemaTexts, humanizeKey, icuEscape } from '../config-schema-text';
import { configSchemaMessages } from '../config-schema-messages.generated';
import { localizeConfigSchema } from '../localize-config-schema';
import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import ko from '../../../i18n/ko.json';

const schema = readConfigSchema() as Record<string, unknown>;
// A fixture catalog that translates every schema message as "FR <English>", so these tests
// hold the mechanism and not the content of fr-CA.json: a missing translation shows English
// and never fails a job (.claude/skills/ui-i18n/SKILL.md).
const FIXTURE: Record<string, string> = Object.fromEntries(
  Object.values(configSchemaMessages).map((d) => [String(d.id), `FR ${String(d.defaultMessage)}`]),
);
const fr = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FIXTURE, onError: () => undefined });
const english = createIntl({ locale: 'en', defaultLocale: 'en', messages: {}, onError: () => undefined });

const property = (root: Record<string, unknown>, ...path: string[]): Record<string, unknown> =>
  path.reduce<Record<string, unknown>>((node, key) => (node.properties as Record<string, Record<string, unknown>>)[key], root);

describe('the configuration schema messages', () => {
  it('are what make ui-i18n-config-schema writes from the template, so a new setting cannot be left out', async () => {
    const committed = readFileSync(OUTPUT, 'utf8');
    expect(committed, 'run make ui-i18n-config-schema, then make ui-i18n-extract').toBe(await renderModule(schemaMessages(schema)));
  });

  it('are all extracted into en.json', () => {
    const missing = Object.keys(configSchemaMessages).filter((id) => !(id in en));
    expect(missing, 'run make ui-i18n-extract').toEqual([]);
  });

  it('format back to exactly the schema text, braces, angle brackets and apostrophes included', () => {
    const texts = collectSchemaTexts(schema);
    expect(texts.length).toBeGreaterThan(100);
    for (const { english: text } of texts) {
      expect(new IntlMessageFormat(icuEscape(text), 'en').format()).toBe(text);
    }
    for (const text of ["it's {a} and <b>", "'{'", "x'{}'y", "a'<b>'c", "''", '{{x}}']) {
      expect(new IntlMessageFormat(icuEscape(text), 'en').format()).toBe(text);
    }
  });

  it('give a property with no title the label the editor makes from its key', () => {
    const labels = collectSchemaTexts(schema).filter((t) => t.kind === 'label');
    expect(labels.length).toBeGreaterThan(0);
    for (const label of labels) expect(label.english).toBe(humanizeKey(label.path[label.path.length - 1]));
  });
});

describe('localizeConfigSchema', () => {
  it('shows the translated text of the settings new in 0.7.0: labels, help text, headings and options', () => {
    const localized = localizeConfigSchema(schema, fr);
    for (const path of [['use_aws_blueprints'], ['blueprint_service'], ['model_routing', 'require_lambda_hook']]) {
      const source = property(schema, ...path);
      const translated = property(localized, ...path);
      expect(translated.title, path.join('.')).toBe(`FR ${String(source.title)}`);
      expect(translated.description, path.join('.')).toBe(`FR ${String(source.description)}`);
    }
    expect(property(localized, 'model_routing').sectionLabel).toBe(`FR ${String(property(schema, 'model_routing').sectionLabel)}`);
    const service = property(localized, 'blueprint_service').enumLabels as Record<string, string>;
    expect(service['textract-insights']).toBe('FR Amazon Textract Insights');
  });

  it('leaves no schema translation in a catalog for a text the schema no longer has', () => {
    for (const catalog of [frCA, ko]) {
      const orphans = Object.keys(catalog).filter((id) => id.startsWith('configSchema.') && !(id in configSchemaMessages));
      expect(orphans).toEqual([]);
    }
  });

  it('keeps the English of a setting whose text differs from the catalogued English, or that the build does not know', () => {
    const changed = structuredClone(schema);
    property(changed, 'use_aws_blueprints').title = 'Use AWS managed blueprints, reworded';
    (changed.properties as Record<string, unknown>).brand_new_setting = {
      type: 'boolean',
      title: 'Brand new',
      description: 'Not catalogued.',
    };
    const localized = localizeConfigSchema(changed, fr);
    expect(property(localized, 'use_aws_blueprints').title).toBe('Use AWS managed blueprints, reworded');
    expect(property(localized, 'use_aws_blueprints').description).not.toBe(property(changed, 'use_aws_blueprints').description);
    expect(property(localized, 'brand_new_setting')).toEqual({ type: 'boolean', title: 'Brand new', description: 'Not catalogued.' });
  });

  it('gives a setting with no title the translation of its key label', () => {
    const label = collectSchemaTexts(schema).find((t) => t.kind === 'label' && t.path.length > 1 && !t.path.includes('items'));
    expect(label).toBeDefined();
    const path = label!.path;
    expect(property(schema, ...path).title).toBeUndefined();
    expect(property(localizeConfigSchema(schema, fr), ...path).title).toBe(`FR ${label!.english}`);
  });

  it('returns the schema untouched under English', () => {
    expect(localizeConfigSchema(schema, english)).toBe(schema);
  });
});
