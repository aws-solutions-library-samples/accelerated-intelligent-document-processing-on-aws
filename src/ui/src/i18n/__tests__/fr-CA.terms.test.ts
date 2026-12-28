// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Terms of the French (Canada) catalog that one glossary row settles across many screens, read from
 * fr-CA.json, so a redraft that brings an older word back fails here rather than on a screen.
 *
 * - forced tool is « outil forcé » in every setting that names it (glossary row forced tool);
 * - a configuration profile is « profil », also where the English still says "version" for it, and
 *   « version » is left to a revision (glossary rows configuration version and revision);
 * - the drag sentences of the Edit Page Grouping board say « au-dessus de », as the routing rules'
 *   and the schema lists' do;
 * - a few entries keep the wording their sibling messages use (the review of PR 3, findings 8 to 15).
 */
import { describe, expect, it } from 'vitest';
import en from '../en.json';
import fr from '../fr-CA.json';

const english = en as Record<string, { defaultMessage: string; description?: string }>;
const french = fr as Record<string, { message: string }>;

describe('the fr-CA terms one glossary row settles', () => {
  it('calls the forced tool « outil forcé » wherever the English names it', () => {
    const naming = Object.keys(english).filter((id) => /forced tool/i.test(english[id].defaultMessage));
    expect(naming.length).toBeGreaterThan(0);
    for (const id of naming) expect(french[id].message, id).toMatch(/outil forcé/i);
    expect(Object.keys(french).filter((id) => /outils? imposés?/i.test(french[id].message))).toEqual([]);
  });

  it('calls a configuration profile « profil » where the English still says version', () => {
    const profiles = [
      'configSchema.preprocessing.enabled.description',
      'configSchema.postprocessing.enabled.description',
      'configuration.bdaSync.activateBody',
      'configuration.bdaSync.activateNoProfile',
      'configuration.bdaSync.noLinkedProject',
      'configuration.bdaSync.syncBody',
      'configuration.blueprints.fromNoLinkedProject',
      'configuration.blueprints.noProjectBody',
      'configuration.layout.saveAsFailed',
      'configuration.layout.tooltipActive',
      'configuration.layout.tooltipCustom',
      'configuration.layout.unsavedManaged',
      'configuration.profiles.createFailed',
      'configuration.profiles.loadedBody',
      'configuration.profiles.nameInvalid',
      'configuration.profiles.nameTooLong',
      'configuration.toolsPanel.savingAndActions',
      'configuration.toolsPanel.versionsHeading',
      'documents.upload.autoImport.alreadyImported',
      'documents.upload.autoImport.unavailable',
      'userManagement.emptyScope.off',
      'userManagement.table.allVersions',
    ];
    for (const id of profiles) {
      expect(english[id].defaultMessage, id).toMatch(/version/i);
      expect(french[id].message, id).toMatch(/profil/i);
      expect(french[id].message, id).not.toMatch(/\bversions?\b/i);
    }
    // The comparison lists profiles or revisions, so its heading names both.
    expect(french['configuration.comparison.header'].message).toMatch(/profils ou versions/);
  });

  it('says « au-dessus de » on every drag board', () => {
    for (const id of [
      'common.pageGrouping.dragOverBefore',
      'common.pageGrouping.dragOverInOrder',
      'common.pageGrouping.dragOverNothing',
      'routing.layout.dragOver',
      'schemaBuilder.canvas.dragOver',
    ]) {
      expect(french[id].message, id).toMatch(/au-dessus/);
    }
  });

  it('introduces a Preview prompts setting as a name, so the sentence agrees with any setting name', () => {
    // {setting} is the setting's own French name: feminine, plural or an infinitive phrase.
    for (const id of ['forcedTool', 'wrapped', 'probe', 'restatesSchema']) {
      const key = `configuration.promptPreview.divergence.${id}`;
      expect(english[key].description, key).toMatch(/worded by its own message/);
      expect(french[key].message, key).toMatch(/^Le paramètre <strong>\{setting\}<\/strong> est activé[ ;]/);
    }
    // The property the probe adds is what the result drops, not the section.
    expect(french['configuration.promptPreview.divergence.probe'].message).toMatch(/ Cette propriété est retirée du résultat/);
  });

  it('keeps the wording each sibling message already uses', () => {
    const say = (id: string): string => french[id].message;
    // An upload result reads like its failure line (« Échec »), with no participle to agree with « vérité terrain ».
    expect(say('discovery.panel.uploadSucceeded')).toMatch(/Téléversement réussi$/);
    expect(say('discovery.panel.uploadFailed')).toMatch(/ Échec /);
    // The two discovery modes' descriptions, and the inspector's Override help texts, are imperatives.
    expect(say('discovery.panel.modeSingleDescription')).toMatch(/^Découvrez /);
    expect(say('discovery.panel.modeMultiDescription')).toMatch(/^Définissez /);
    for (const id of ['extractionModelHelp', 'systemPromptHelp', 'taskPromptHelp']) {
      expect(say(`schemaBuilder.inspector.${id}`), id).toMatch(/^Remplacez /);
    }
    // « aucune » takes a « ne ».
    for (const id of ['maxItemsDescription', 'maxContainsDescription']) {
      expect(say(`schemaBuilder.constraints.array.${id}`), id).toMatch(/pour ne fixer aucune limite\.$/);
    }
    // The catalog's packet term, and one French form for JSON Schema on the Multiple Documents tab.
    expect(say('discovery.multiDoc.intro')).toMatch(/paquets multisections/);
    expect(say('discovery.multiDoc.intro')).toMatch(/un schéma JSON pour chaque classe/);
    expect(say('discovery.multiDoc.startDescription')).toMatch(/schémas JSON/);
    expect(say('discovery.multiDoc.intro')).not.toMatch(/JSON Schema/);
    // The undeclared item type is a word, so it is French inside the JSON Schema notation.
    expect(say('schemaBuilder.diagram.arrayOfItem')).toBe('array[élément]');
  });

  it('says « exactitude » for accuracy in the schema editors and Discovery (« précision » is precision)', () => {
    // Scoped to this change's own screens: older entries elsewhere are swept in a change of their own.
    const accuracy = Object.keys(english).filter(
      (id) => /^(schemaBuilder|discovery)\./.test(id) && /accura/i.test(english[id].defaultMessage),
    );
    expect(accuracy.length).toBeGreaterThan(0);
    for (const id of accuracy) {
      expect(french[id].message, id).toMatch(/exactitude/i);
      expect(french[id].message, id).not.toMatch(/précision/i);
    }
  });

  it('writes a French ellipsis in prose as the one character …, on the screens this change translates', () => {
    // An ellipsis inside an example ARN stays as the English writes it.
    const examples = new Set(['configuration.bdaSync.arnPlaceholder', 'configuration.bdaSync.arnPlaceholderTextractInsights']);
    const prose = Object.keys(french).filter(
      (id) => /^(configuration|discovery|schemaBuilder|common\.pageGrouping|routing\.layout)\./.test(id) && !examples.has(id),
    );
    expect(prose.length).toBeGreaterThan(0);
    expect(prose.filter((id) => french[id].message.includes('...'))).toEqual([]);
    for (const id of examples) expect(french[id].message, id).toMatch(/\/\.\.\.$/);
  });

  it('words each Discovery and schema text as the catalog words its older siblings (second review of PR 3)', () => {
    const say = (id: string): string => french[id].message;
    // The Add Attribute option keeps the stored type keyword, as the inspector's option for the same choice does.
    expect(say('schemaBuilder.builder.simpleValues')).toBe('📝 Valeurs simples (string)');
    expect(say('schemaBuilder.inspector.arrayItemSimple')).toBe('Simple ({type})');
    // "Find …" filters say « Trouver », "Created" says « Créé ».
    for (const id of ['discovery.multiDoc.filterPlaceholder', 'discovery.panel.filterPlaceholder']) {
      expect(say(id), id).toBe('Trouver des travaux de découverte');
    }
    for (const id of ['discovery.job.labelCreated', 'discovery.multiDoc.columnCreated', 'discovery.panel.columnCreated']) {
      expect(say(id), id).toBe('Créé');
    }
    expect(say('configuration.versionsTable.columnCreated')).toBe('Créé');
    // A queued job, and a status that reads as a bare noun like its column's others.
    // Both tabs show the same English for a queued job; it reads one way on both.
    for (const id of ['discovery.multiDoc.waitingInQueue', 'discovery.panel.waitingInQueue']) {
      expect(say(id), id).toBe('En file d’attente…');
    }
    expect(say('discovery.multiDoc.statusAnalyzing')).toBe('ANALYSE');
    // One French form for JSON Schema in the contains rule, and the inspector's help in the imperative.
    expect(say('schemaBuilder.constraints.contains.modeCustom')).toMatch(/^Schéma JSON /);
    expect(say('schemaBuilder.constraints.contains.customHelp')).toMatch(/^Schéma JSON auquel /);
    expect(say('schemaBuilder.inspector.refClassHelp')).toMatch(/^Créez un lien /);
  });
});
