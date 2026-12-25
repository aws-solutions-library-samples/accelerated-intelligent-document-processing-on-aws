#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Writes the configuration editor's schema text as UI messages (issue #3061).
 *
 *   node scripts/i18n/config-schema-messages.mjs [--check]
 *
 * The configuration editor shows labels, section headings, help text and option names
 * that come from the configuration schema in `patterns/unified/template.yaml`
 * (`UpdateSchemaConfigG2.Properties.Schema`), not from the UI's source, so neither the
 * message extraction nor the string-debt gate could see them. This reads that schema,
 * collects every text the editor shows (`collectSchemaTexts` in
 * `src/components/configuration-layout/config-schema-text.ts`, which the editor uses to
 * look the translations up) and writes them into
 * `src/components/configuration-layout/config-schema-messages.generated.ts` as one
 * `defineMessages` call, so `make ui-i18n-extract` puts them in `en.json` and they are
 * translated like any other message. `make ui-i18n-config-schema` runs it.
 *
 * `--check` writes nothing and exits 1 when the committed file is not what the schema
 * produces; `src/components/configuration-layout/__tests__/config-schema-messages.test.ts`
 * makes the same comparison in the UI test suite, so a setting added to the schema
 * without re-running this fails both CIs instead of showing English to a French user.
 */
import { readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import yaml from 'js-yaml';
import prettier from 'prettier';

import { collectSchemaTexts, icuEscape } from '../../src/components/configuration-layout/config-schema-text.ts';

const UI_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
export const TEMPLATE = join(UI_ROOT, '..', '..', 'patterns', 'unified', 'template.yaml');
export const OUTPUT = join(UI_ROOT, 'src', 'components', 'configuration-layout', 'config-schema-messages.generated.ts');
const SCHEMA_RESOURCE = 'UpdateSchemaConfigG2';

// The CloudFormation short-form tags the template uses, read as plain values: the schema
// itself holds none, and the rest of the template only has to parse.
const CFN_TAGS = [
  'Ref',
  'Sub',
  'If',
  'GetAtt',
  'Equals',
  'Not',
  'And',
  'Or',
  'Join',
  'Select',
  'Split',
  'Condition',
  'FindInMap',
  'Base64',
  'Cidr',
  'GetAZs',
  'ImportValue',
];
const CFN_SCHEMA = yaml.DEFAULT_SCHEMA.extend(
  CFN_TAGS.flatMap((tag) => ['scalar', 'sequence', 'mapping'].map((kind) => new yaml.Type(`!${tag}`, { kind, construct: (data) => data }))),
);

/** The configuration schema the stack stores, as the template declares it. */
export function readConfigSchema(templatePath = TEMPLATE) {
  const template = yaml.load(readFileSync(templatePath, 'utf8'), { schema: CFN_SCHEMA });
  const schema = template?.Resources?.[SCHEMA_RESOURCE]?.Properties?.Schema;
  if (!schema || typeof schema !== 'object') throw new Error(`${templatePath}: no Resources.${SCHEMA_RESOURCE}.Properties.Schema`);
  return schema;
}

/** The translator's note for a text: what it is, where it shows and which setting it belongs to. */
function schemaTextNote(text) {
  const setting = text.path.filter((p) => p !== 'items').join('.');
  const where = `configuration editor (Configuration page), setting ${setting}`;
  const markdown = ' Markdown: text between backticks is code or a stored value, keep it exactly as written.';
  switch (text.kind) {
    case 'title':
    case 'label':
      return `Label of a setting in the ${where}.`;
    case 'description':
      return `Help text under a setting or section heading in the ${where}.${markdown}`;
    case 'sectionLabel':
      return `Heading of a section of settings in the ${where}.`;
    case 'listLabel':
      return `Heading of a list of entries in the ${where}; the editor adds the number of entries after it.`;
    case 'itemLabel':
      return `Name of one entry of a list in the ${where}, used as "Add <name>" and "<name> 2".`;
    case 'enum':
      return `Name of the option "${text.value ?? ''}" of a drop-down in the ${where}.`;
    default:
      return `Text in the ${where}.`;
  }
}

/** The messages, in schema order, refusing two texts with one id. */
export function schemaMessages(schema) {
  const byId = new Map();
  for (const text of collectSchemaTexts(schema)) {
    const previous = byId.get(text.id);
    if (previous)
      throw new Error(`two schema texts map to the message id ${text.id}: ${previous.path.join('.')} and ${text.path.join('.')}`);
    byId.set(text.id, text);
  }
  return [...byId.values()].map((text) => ({ id: text.id, defaultMessage: icuEscape(text.english), description: schemaTextNote(text) }));
}

/** The generated module's source, formatted as `npm run lint` requires. */
export async function renderModule(messages) {
  const entries = messages
    .map(
      (m) =>
        `  ${JSON.stringify(m.id)}: { id: ${JSON.stringify(m.id)}, defaultMessage: ${JSON.stringify(m.defaultMessage)}, description: ${JSON.stringify(m.description)} },`,
    )
    .join('\n');
  const source = [
    '// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.',
    '// SPDX-License-Identifier: MIT-0',
    '',
    '// GENERATED by `make ui-i18n-config-schema` (scripts/i18n/config-schema-messages.mjs) from the',
    '// configuration schema in patterns/unified/template.yaml. Do not edit: change the schema and re-run it.',
    '// The configuration editor looks these up through localize-config-schema.ts (issue #3061).',
    '',
    "import { defineMessages } from 'react-intl';",
    '',
    'export const configSchemaMessages = defineMessages({',
    entries,
    '});',
    '',
  ].join('\n');
  const options = (await prettier.resolveConfig(OUTPUT)) ?? {};
  return prettier.format(source, { ...options, filepath: OUTPUT });
}

async function main() {
  const check = process.argv.includes('--check');
  const rendered = await renderModule(schemaMessages(readConfigSchema()));
  let current = '';
  try {
    current = readFileSync(OUTPUT, 'utf8');
  } catch {
    current = '';
  }
  const shown = relative(process.cwd(), OUTPUT);
  if (check) {
    if (current !== rendered) {
      console.error(`${shown} is out of date with the configuration schema: run make ui-i18n-config-schema, then make ui-i18n-extract.`);
      process.exit(1);
    }
    console.log(`${shown} matches the configuration schema.`);
    return;
  }
  if (current === rendered) {
    console.log(`${shown} already matches the configuration schema.`);
    return;
  }
  writeFileSync(OUTPUT, rendered);
  console.log(`wrote ${shown}; run make ui-i18n-extract next.`);
}

// Run only when started as a script, not when the UI tests import it; argv[1] is resolved
// through realpath because it is not canonical under a symlinked checkout (as coverage.mjs does).
const isEntryPoint = () => {
  try {
    return Boolean(process.argv[1]) && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url);
  } catch {
    return false;
  }
};

if (isEntryPoint()) {
  await main();
}
