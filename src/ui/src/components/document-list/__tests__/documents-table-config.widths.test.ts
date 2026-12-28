// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Each column of the Documents list is wide enough for its header, in French (Canada) and in English, at the
 * default font. jsdom has no layout, so the header widths are measured, not rendered: Noto Sans Bold at 14 px,
 * the font the screen review's browser draws them in, and a sortable header cell takes 56 px beside its text
 * (see the comment above COLUMN_DEFINITIONS_MAIN). Each measured text is checked against the catalogs, so a
 * header whose words change fails here until it is measured again.
 */

import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import { COLUMN_DEFINITIONS_MAIN } from '../documents-table-config';

/** The room a sortable header cell takes beside its text: 20 px before, 36 px after. */
const HEADER_ROOM_PX = 56;

/** Each header's text and its width in px, Noto Sans Bold 14 px, in French (Canada) and in English. */
const MEASURED: Record<string, { readonly fr: readonly [string, number]; readonly en: readonly [string, number] }> = {
  objectKey: { fr: ['Identifiant de document', 171.23], en: ['Document ID', 92.2] },
  testRunId: { fr: ['Exécution de test', 120.38], en: ['Test Run', 59.72] },
  objectStatus: { fr: ['Statut', 43.61], en: ['Status', 44.48] },
  configVersion: { fr: ['Profil de config.', 109.53], en: ['Config Profile', 94.77] },
  initialEventTime: { fr: ['Soumis', 50.56], en: ['Submitted', 73.09] },
  completionTime: { fr: ['Terminé', 57.27], en: ['Completed', 75.97] },
  duration: { fr: ['Durée', 42.2], en: ['Duration', 62.31] },
  evaluationStatus: { fr: ['Évaluation', 74.41], en: ['Evaluation', 74.41] },
  confidenceAlertCount: { fr: ['Alertes de confiance', 142.2], en: ['Confidence Alerts', 123.55] },
  missingRequiredFieldCount: { fr: ['Champs obligatoires manquants', 227.28], en: ['Missing Required Fields', 164.36] },
  processingIssueCount: { fr: ['Problèmes de traitement', 174.91], en: ['Processing Issues', 122.7] },
  hitlStatus: { fr: ['Statut de la révision', 139.8], en: ['Review Status', 97.58] },
  hitlReviewOwner: { fr: ['Responsable de la révision', 184.2], en: ['Review Owner', 100.06] },
  hitlReviewedBy: { fr: ['Révision terminée par', 154.02], en: ['Review Completed By', 150.08] },
};

const FR = frCA as Record<string, { message: string }>;
const EN = en as Record<string, { defaultMessage: string }>;

describe('the Documents list column widths', () => {
  const columns = COLUMN_DEFINITIONS_MAIN([], 'TEST');

  it('measures every column, Test Studio view included', () => {
    expect(columns.map((c) => c.id).sort()).toEqual(Object.keys(MEASURED).sort());
  });

  it.each(columns.map((c) => [c.id as string, c.width as number] as const))(
    'gives %s room for its French (Canada) and English header',
    (id, width) => {
      const { fr, en: english } = MEASURED[id];
      expect(FR[`documents.table.column.${id}`].message).toBe(fr[0]);
      expect(EN[`documents.table.column.${id}`].defaultMessage).toBe(english[0]);
      expect(width).toBeGreaterThanOrEqual(Math.ceil(Math.max(fr[1], english[1])) + HEADER_ROOM_PX);
    },
  );
});
