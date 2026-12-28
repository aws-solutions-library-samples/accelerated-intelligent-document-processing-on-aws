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
 *   and the schema lists' do.
 */
import { describe, expect, it } from 'vitest';
import en from '../en.json';
import fr from '../fr-CA.json';

const english = en as Record<string, { defaultMessage: string }>;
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
});
