// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Every plural message the Test Studio screens added for French (Canada), formatted from the real
 * catalog at 0, 1 and 2, and each count review-pr2.md B1 made a plural so its French agrees. French puts 0 and 1 in `one`, so each case also pins how 0 reads: as a
 * count, not as « ce document ». The other arguments hold sample values; the run statuses are the
 * catalog's, as the Abort dialog passes them.
 */

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const intl = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  messages: FR,
  onError: (err) => {
    throw err;
  },
});

/** Message id, its plural argument, the other arguments, and the French at 0, 1 and 2. */
const CASES: [string, string, Record<string, string | number>, [string, string, string]][] = [
  [
    'testStudio.abortTestModal.confirm',
    'count',
    {},
    [
      'Voulez-vous vraiment interrompre l’exécution de test suivante?',
      'Voulez-vous vraiment interrompre l’exécution de test suivante?',
      'Voulez-vous vraiment interrompre les exécutions de test suivantes?',
    ],
  ],
  [
    'testStudio.abortTestModal.someNotAbortable',
    'count',
    { queued: FR['testStudio.runStatus.queued'], running: FR['testStudio.runStatus.running'] },
    [
      '0 exécution de test ne peut pas être interrompue (seules les exécutions de test au statut EN FILE D’ATTENTE ou EN COURS D’EXÉCUTION peuvent être interrompues).',
      '1 exécution de test ne peut pas être interrompue (seules les exécutions de test au statut EN FILE D’ATTENTE ou EN COURS D’EXÉCUTION peuvent être interrompues).',
      '2 exécutions de test ne peuvent pas être interrompues (seules les exécutions de test au statut EN FILE D’ATTENTE ou EN COURS D’EXÉCUTION peuvent être interrompues).',
    ],
  ],
  [
    'testStudio.annotationWorkspace.assignedDocuments',
    'count',
    { email: 'ana@example.com' },
    ['0 document attribué à ana@example.com.', '1 document attribué à ana@example.com.', '2 documents attribués à ana@example.com.'],
  ],
  [
    'testStudio.annotationWorkspace.claimFailed',
    'count',
    { keys: 'a.pdf, b.pdf' },
    [
      '0 document n’a pas été pris en charge, généralement parce qu’un autre annotateur l’a pris en premier\u00a0: a.pdf, b.pdf',
      '1 document n’a pas été pris en charge, généralement parce qu’un autre annotateur l’a pris en premier\u00a0: a.pdf, b.pdf',
      '2 documents n’ont pas été pris en charge, généralement parce qu’un autre annotateur les a pris en premier\u00a0: a.pdf, b.pdf',
    ],
  ],
  [
    'testStudio.annotationWorkspace.claimedMany',
    'count',
    {},
    [
      '0 document pris en charge. Traitez-le dans Accueil › Tâches.',
      '1 document pris en charge. Traitez-le dans Accueil › Tâches.',
      '2 documents pris en charge. Traitez-les dans Accueil › Tâches.',
    ],
  ],
  [
    'testStudio.annotationWorkspace.labelingProgress',
    'total',
    { labeled: 3 },
    [
      '3 sur 0 document étiqueté. Les documents apparaissent dans la file d’attente à mesure qu’ils sont terminés — cette page s’actualise d’elle-même, inutile de la recharger.',
      '3 sur 1 document étiqueté. Les documents apparaissent dans la file d’attente à mesure qu’ils sont terminés — cette page s’actualise d’elle-même, inutile de la recharger.',
      '3 sur 2 documents étiquetés. Les documents apparaissent dans la file d’attente à mesure qu’ils sont terminés — cette page s’actualise d’elle-même, inutile de la recharger.',
    ],
  ],
  ['testStudio.annotationWorkspace.matches', 'count', {}, ['0 résultat', '1 résultat', '2 résultats']],
  [
    'testStudio.annotationWorkspace.unassignedDocuments',
    'count',
    {},
    ['0 document désattribué.', '1 document désattribué.', '2 documents désattribués.'],
  ],
  [
    'testStudio.createTestSetWizard.createdFromPattern',
    'count',
    { name: 'Factures' },
    [
      'Jeu de tests «\u00a0Factures\u00a0» créé à partir de 0 fichier correspondant.',
      'Jeu de tests «\u00a0Factures\u00a0» créé à partir de 1 fichier correspondant.',
      'Jeu de tests «\u00a0Factures\u00a0» créé à partir de 2 fichiers correspondants.',
    ],
  ],
  [
    'testStudio.deleteTestModal.confirmRuns',
    'count',
    {},
    [
      'Voulez-vous vraiment supprimer l’exécution de test suivante?',
      'Voulez-vous vraiment supprimer l’exécution de test suivante?',
      'Voulez-vous vraiment supprimer les exécutions de test suivantes?',
    ],
  ],
  [
    'testStudio.deleteTestModal.confirmSets',
    'count',
    {},
    [
      'Voulez-vous vraiment supprimer le jeu de tests suivant?',
      'Voulez-vous vraiment supprimer le jeu de tests suivant?',
      'Voulez-vous vraiment supprimer les jeux de tests suivants?',
    ],
  ],
  [
    'testStudio.generateDraftLabels.headerDescription',
    'count',
    { testSetId: 'factures-2026' },
    ['factures-2026 · 0 document', 'factures-2026 · 1 document', 'factures-2026 · 2 documents'],
  ],
  ['testStudio.generateDraftLabels.labelCount', 'count', {}, ['Étiqueter 0 document', 'Étiqueter 1 document', 'Étiqueter 2 documents']],
  [
    'testStudio.generateDraftLabels.replaceHeader',
    'count',
    {},
    [
      'Les ébauches d’étiquettes de 0 document seront remplacées',
      'Les ébauches d’étiquettes de 1 document seront remplacées',
      'Les ébauches d’étiquettes de 2 documents seront remplacées',
    ],
  ],
  [
    'testStudio.generateDraftLabels.selected',
    'count',
    {},
    [
      '0 document sélectionné. Votre sélection est conservée d’une page à l’autre.',
      '1 document sélectionné. Votre sélection est conservée d’une page à l’autre.',
      '2 documents sélectionnés. Votre sélection est conservée d’une page à l’autre.',
    ],
  ],
  [
    'testStudio.generateDraftLabels.selectedAcrossPages',
    'count',
    {},
    [
      '0 document sélectionné sur l’ensemble des pages. Votre sélection est conservée d’une page à l’autre.',
      '1 document sélectionné sur l’ensemble des pages. Votre sélection est conservée d’une page à l’autre.',
      '2 documents sélectionnés sur l’ensemble des pages. Votre sélection est conservée d’une page à l’autre.',
    ],
  ],
  [
    'testStudio.publishVersion.body',
    'count',
    {},
    [
      'Enregistre une version numérotée de ce jeu de tests (0 document) et copie la vérité terrain que portent actuellement ses documents, afin qu’une exécution de test puisse nommer l’état des étiquettes par rapport auquel elle a été notée. Les annotations et les générations d’ébauches d’étiquettes ultérieures ne modifient pas le contenu de cette version. La publication d’un grand jeu prend un moment pendant la copie des étiquettes.',
      'Enregistre une version numérotée de ce jeu de tests (1 document) et copie la vérité terrain que portent actuellement ses documents, afin qu’une exécution de test puisse nommer l’état des étiquettes par rapport auquel elle a été notée. Les annotations et les générations d’ébauches d’étiquettes ultérieures ne modifient pas le contenu de cette version. La publication d’un grand jeu prend un moment pendant la copie des étiquettes.',
      'Enregistre une version numérotée de ce jeu de tests (2 documents) et copie la vérité terrain que portent actuellement ses documents, afin qu’une exécution de test puisse nommer l’état des étiquettes par rapport auquel elle a été notée. Les annotations et les générations d’ébauches d’étiquettes ultérieures ne modifient pas le contenu de cette version. La publication d’un grand jeu prend un moment pendant la copie des étiquettes.',
    ],
  ],
  [
    'testStudio.removeDocuments.body',
    'count',
    {},
    [
      'Retire ces 0 documents du jeu de tests\u00a0: leurs fichiers et toutes leurs étiquettes sont supprimés. Les versions que vous avez déjà publiées ne sont pas touchées.',
      'Retire ce document du jeu de tests\u00a0: le fichier et toutes ses étiquettes sont supprimés. Les versions que vous avez déjà publiées ne sont pas touchées.',
      'Retire ces 2 documents du jeu de tests\u00a0: leurs fichiers et toutes leurs étiquettes sont supprimés. Les versions que vous avez déjà publiées ne sont pas touchées.',
    ],
  ],
  ['testStudio.removeDocuments.confirm', 'count', {}, ['Retirer 0 document', 'Retirer 1 document', 'Retirer 2 documents']],
  ['testStudio.removeDocuments.header', 'count', {}, ['Retirer 0 document', 'Retirer 1 document', 'Retirer 2 documents']],
  [
    'testStudio.removeDocuments.reviewedWarning',
    'reviewed',
    {},
    [
      '0 de ces documents porte des étiquettes révisées. Ce travail de révision ne pourra pas être récupéré.',
      '1 de ces documents porte des étiquettes révisées. Ce travail de révision ne pourra pas être récupéré.',
      '2 de ces documents portent des étiquettes révisées. Ce travail de révision ne pourra pas être récupéré.',
    ],
  ],
  [
    'testStudio.results.omittedDetail.body',
    'count',
    { parts: 'les mesures par champ' },
    [
      'L’élément suivant de cette exécution n’est pas affiché, car ses données sont trop volumineuses pour être enregistrées ou renvoyées avec le reste des résultats\u00a0: les mesures par champ. Son exactitude, sa confiance moyenne, son score pondéré moyen et son coût total sont complets.',
      'L’élément suivant de cette exécution n’est pas affiché, car ses données sont trop volumineuses pour être enregistrées ou renvoyées avec le reste des résultats\u00a0: les mesures par champ. Son exactitude, sa confiance moyenne, son score pondéré moyen et son coût total sont complets.',
      'Les éléments suivants de cette exécution ne sont pas affichés, car leurs données sont trop volumineuses pour être enregistrées ou renvoyées avec le reste des résultats\u00a0: les mesures par champ. Son exactitude, sa confiance moyenne, son score pondéré moyen et son coût total sont complets.',
    ],
  ],
  [
    'testStudio.reviewEffort.descriptionChoose',
    'count',
    { testSetId: 'factures-2026' },
    [
      'factures-2026 · 0 document avec des ébauches d’étiquettes · choisissez la quantité à réviser',
      'factures-2026 · 1 document avec des ébauches d’étiquettes · choisissez la quantité à réviser',
      'factures-2026 · 2 documents avec des ébauches d’étiquettes · choisissez la quantité à réviser',
    ],
  ],
  [
    'testStudio.reviewEffort.descriptionNoDraftsFirst',
    'inspected',
    { testSetId: 'factures-2026' },
    [
      'factures-2026 · aucune ébauche d’étiquettes parmi les 0 premiers documents échantillonnés',
      'factures-2026 · aucune ébauche d’étiquettes parmi le premier document échantillonné',
      'factures-2026 · aucune ébauche d’étiquettes parmi les 2 premiers documents échantillonnés',
    ],
  ],
  [
    'testStudio.reviewEffort.descriptionNoDraftsOf',
    'setDocs',
    { testSetId: 'factures-2026', inspected: 5 },
    [
      'factures-2026 · aucune ébauche d’étiquettes parmi 5 documents échantillonnés sur 0',
      'factures-2026 · aucune ébauche d’étiquettes parmi 5 documents échantillonnés sur 1',
      'factures-2026 · aucune ébauche d’étiquettes parmi 5 documents échantillonnés sur 2',
    ],
  ],
  [
    'testStudio.reviewEffort.everythingEstimate',
    'total',
    { effort: '≈2 h' },
    [
      'Les 0 documents sont vérifiés par une personne (≈2 h). Confiance maximale dans le résultat; effort maximal.',
      'Le document est vérifié par une personne (≈2 h). Confiance maximale dans le résultat; effort maximal.',
      'Les 2 documents sont tous vérifiés par une personne (≈2 h). Confiance maximale dans le résultat; effort maximal.',
    ],
  ],
  [
    'testStudio.reviewEffort.observationsAcross',
    'count',
    { bins: 7 },
    ['0 observation dans 7 des 10 tranches', '1 observation dans 7 des 10 tranches', '2 observations dans 7 des 10 tranches'],
  ],
  ['testStudio.reviewEffort.ofDocuments', 'count', {}, ['sur 0 document', 'sur 1 document', 'sur 2 documents']],
  [
    'testStudio.reviewEffort.sampleBodyFirst',
    'inspected',
    {},
    [
      'L’estimation a lu les 0 premiers documents de ce jeu, et chacun porte déjà une vérité terrain\u00a0: elle ne trouve donc rien à réviser. Les documents hors de l’échantillon n’ont pas été lus; passez à la file d’attente d’annotation pour les voir tous.',
      'L’estimation a lu le premier document de ce jeu, et chacun porte déjà une vérité terrain\u00a0: elle ne trouve donc rien à réviser. Les documents hors de l’échantillon n’ont pas été lus; passez à la file d’attente d’annotation pour les voir tous.',
      'L’estimation a lu les 2 premiers documents de ce jeu, et chacun porte déjà une vérité terrain\u00a0: elle ne trouve donc rien à réviser. Les documents hors de l’échantillon n’ont pas été lus; passez à la file d’attente d’annotation pour les voir tous.',
    ],
  ],
  [
    'testStudio.reviewEffort.sampleBodyOf',
    'setDocs',
    { inspected: 5 },
    [
      'L’estimation a lu 5 sur 0 document de ce jeu, et chacun porte déjà une vérité terrain\u00a0: elle ne trouve donc rien à réviser. Les documents hors de l’échantillon n’ont pas été lus; passez à la file d’attente d’annotation pour les voir tous.',
      'L’estimation a lu 5 sur 1 document de ce jeu, et chacun porte déjà une vérité terrain\u00a0: elle ne trouve donc rien à réviser. Les documents hors de l’échantillon n’ont pas été lus; passez à la file d’attente d’annotation pour les voir tous.',
      'L’estimation a lu 5 sur 2 documents de ce jeu, et chacun porte déjà une vérité terrain\u00a0: elle ne trouve donc rien à réviser. Les documents hors de l’échantillon n’ont pas été lus; passez à la file d’attente d’annotation pour les voir tous.',
    ],
  ],
  [
    'testStudio.reviewEffort.sampledFirst',
    'inspected',
    {},
    ['les 0 premiers documents échantillonnés', 'le premier document échantillonné', 'les 2 premiers documents échantillonnés'],
  ],
  [
    'testStudio.reviewEffort.sampledOf',
    'setDocs',
    { inspected: 5 },
    ['5 échantillonnés sur 0 document', '5 échantillonnés sur 1 document', '5 échantillonnés sur 2 documents'],
  ],
  [
    'testStudio.reviewEffort.sampledOfTotal',
    'total',
    { sampled: 5 },
    ['5 échantillonnés sur 0 document', '5 échantillonnés sur 1 document', '5 échantillonnés sur 2 documents'],
  ],
  ['testStudio.reviewEffort.targetLine', 'count', {}, ['0 doc → cible', '1 doc → cible', '2 docs → cible']],
  ['testStudio.reviewEffort.tooltipLabel', 'count', {}, ['0 document révisé', '1 document révisé', '2 documents révisés']],
  [
    'testStudio.reviewEffort.worstFirstEstimate',
    'total',
    { count: 4, low: 3, high: 6 },
    [
      'Concentrez l’effort là où le modèle est le moins sûr — environ 4 sur 0 document (3–6). Meilleur gain d’exactitude par heure.',
      'Concentrez l’effort là où le modèle est le moins sûr — environ 4 sur 1 document (3–6). Meilleur gain d’exactitude par heure.',
      'Concentrez l’effort là où le modèle est le moins sûr — environ 4 sur 2 documents (3–6). Meilleur gain d’exactitude par heure.',
    ],
  ],
  [
    'testStudio.runner.context.default',
    'files',
    { testSetName: 'factures (*.pdf)', versionName: 'lending' },
    [
      'Jeu de tests\u00a0: factures (*.pdf) avec le profil (lending) et 0 fichier',
      'Jeu de tests\u00a0: factures (*.pdf) avec le profil (lending) et 1 fichier',
      'Jeu de tests\u00a0: factures (*.pdf) avec le profil (lending) et 2 fichiers',
    ],
  ],
  [
    'testStudio.testSetDetail.documentsArriving',
    'count',
    {},
    [
      'Les documents arrivent — ce jeu compte maintenant 0 document.',
      'Les documents arrivent — ce jeu compte maintenant 1 document.',
      'Les documents arrivent — ce jeu compte maintenant 2 documents.',
    ],
  ],
  [
    'testStudio.testSetDetail.labelingComplete',
    'labeled',
    {},
    [
      'Génération des ébauches d’étiquettes terminée — 0 document étiqueté. Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
      'Génération des ébauches d’étiquettes terminée — 1 document étiqueté. Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
      'Génération des ébauches d’étiquettes terminée — 2 documents étiquetés. Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
    ],
  ],
  [
    'testStudio.testSetDetail.labelingCompleteWithSkips',
    'labeled',
    { skipped: 2 },
    [
      'Génération des ébauches d’étiquettes terminée — 0 document étiqueté, 2 ignorés (vérité terrain déjà présente). Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
      'Génération des ébauches d’étiquettes terminée — 1 document étiqueté, 2 ignorés (vérité terrain déjà présente). Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
      'Génération des ébauches d’étiquettes terminée — 2 documents étiquetés, 2 ignorés (vérité terrain déjà présente). Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
    ],
  ],
  [
    'testStudio.testSetDetail.labelingInProgress',
    'total',
    { labeled: 3 },
    [
      'Génération des ébauches d’étiquettes en cours — 3 sur 0 document étiqueté. Les étiquettes apparaissent ici au fur et à mesure.',
      'Génération des ébauches d’étiquettes en cours — 3 sur 1 document étiqueté. Les étiquettes apparaissent ici au fur et à mesure.',
      'Génération des ébauches d’étiquettes en cours — 3 sur 2 documents étiquetés. Les étiquettes apparaissent ici au fur et à mesure.',
    ],
  ],
  [
    'testStudio.testSetDetail.labelingSkipping',
    'count',
    {},
    [
      '0 document qui a déjà une vérité terrain est ignoré.',
      '1 document qui a déjà une vérité terrain est ignoré.',
      '2 documents qui ont déjà une vérité terrain sont ignorés.',
    ],
  ],
  [
    'testStudio.testSetDetail.noneFlagged',
    'fields',
    {},
    ['Aucun champ signalé sur 0', 'Aucun champ signalé sur 1', 'Aucun champ signalé sur 2'],
  ],
  ['testStudio.testSetDetail.removed', 'count', {}, ['0 document retiré.', '1 document retiré.', '2 documents retirés.']],
  [
    'testStudio.testSetDetail.someFlagged',
    'fields',
    { alerts: 4 },
    ['4 sur 0 champ signalé', '4 sur 1 champ signalé', '4 sur 2 champs signalés'],
  ],
  [
    'testStudio.testSets.deleteQuestion',
    'count',
    {},
    [
      'Voulez-vous vraiment supprimer le jeu de tests suivant?',
      'Voulez-vous vraiment supprimer le jeu de tests suivant?',
      'Voulez-vous vraiment supprimer les jeux de tests suivants?',
    ],
  ],
  [
    'testStudio.testSets.deleted',
    'count',
    {},
    ['0 jeu de tests supprimé avec succès', '1 jeu de tests supprimé avec succès', '2 jeux de tests supprimés avec succès'],
  ],
  [
    'testStudio.testSets.updatedNotice',
    'count',
    { name: 'Factures' },
    [
      'Jeu de tests «\u00a0Factures\u00a0» mis à jour — il contient maintenant 0 document.',
      'Jeu de tests «\u00a0Factures\u00a0» mis à jour — il contient maintenant 1 document.',
      'Jeu de tests «\u00a0Factures\u00a0» mis à jour — il contient maintenant 2 documents.',
    ],
  ],
  ['testStudio.testSetDetail.counterMatching', 'matches', {}, ['(0 correspondant)', '(1 correspondant)', '(2 correspondants)']],
  [
    'testStudio.testSetDetail.counterRowsOfMatching',
    'matches',
    { shown: 3 },
    ['(3 sur 0 correspondant)', '(3 sur 1 correspondant)', '(3 sur 2 correspondants)'],
  ],
  [
    'testStudio.annotationWorkspace.statusNote',
    'completed',
    { total: 2000 },
    ['0 document terminé sur 2\u00a0000', '1 document terminé sur 2\u00a0000', '2 documents terminés sur 2\u00a0000'],
  ],
  [
    'testStudio.annotationWorkspace.statusNote',
    'total',
    { completed: 0 },
    ['0 document terminé sur 0', '0 document terminé sur 1', '0 document terminé sur 2'],
  ],
  [
    'testStudio.annotationWorkspace.orderingCovers',
    'inspected',
    { total: 2000 },
    [
      'L’ordre porte sur le 0 document examiné jusqu’ici, et non sur l’ensemble des 2\u00a0000.',
      'L’ordre porte sur le 1 document examiné jusqu’ici, et non sur l’ensemble des 2\u00a0000.',
      'L’ordre porte sur les 2 documents examinés jusqu’ici, et non sur l’ensemble des 2\u00a0000.',
    ],
  ],
  [
    'testStudio.testSetDetail.labelingCompleteWithSkips',
    'skipped',
    { labeled: 3 },
    [
      'Génération des ébauches d’étiquettes terminée — 3 documents étiquetés, 0 ignoré (vérité terrain déjà présente). Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
      'Génération des ébauches d’étiquettes terminée — 3 documents étiquetés, 1 ignoré (vérité terrain déjà présente). Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
      'Génération des ébauches d’étiquettes terminée — 3 documents étiquetés, 2 ignorés (vérité terrain déjà présente). Révisez d’abord les documents qui ont le plus d’alertes de confiance, puis publiez une version pour les figer comme vérité terrain.',
    ],
  ],
  [
    'testStudio.reviewEffort.degenerateBody',
    'bins',
    {},
    [
      'Seulement 0 tranche de confiance sur 10 contient des observations; trier les documents les moins fiables d’abord est donc presque arbitraire. Tout réviser est le choix le plus sûr.',
      'Seulement 1 tranche de confiance sur 10 contient des observations; trier les documents les moins fiables d’abord est donc presque arbitraire. Tout réviser est le choix le plus sûr.',
      'Seulement 2 tranches de confiance sur 10 contiennent des observations; trier les documents les moins fiables d’abord est donc presque arbitraire. Tout réviser est le choix le plus sûr.',
    ],
  ],
  [
    'testStudio.reviewEffort.descriptionNoDraftsOf',
    'inspected',
    { testSetId: 'factures-2026', setDocs: 9 },
    [
      'factures-2026 · aucune ébauche d’étiquettes parmi 0 document échantillonné sur 9',
      'factures-2026 · aucune ébauche d’étiquettes parmi 1 document échantillonné sur 9',
      'factures-2026 · aucune ébauche d’étiquettes parmi 2 documents échantillonnés sur 9',
    ],
  ],
  [
    'testStudio.reviewEffort.sampledOf',
    'inspected',
    { setDocs: 9 },
    ['0 échantillonné sur 9 documents', '1 échantillonné sur 9 documents', '2 échantillonnés sur 9 documents'],
  ],
  [
    'testStudio.reviewEffort.sampledOfTotal',
    'sampled',
    { total: 9 },
    ['0 échantillonné sur 9 documents', '1 échantillonné sur 9 documents', '2 échantillonnés sur 9 documents'],
  ],
  [
    'testStudio.annotationWorkspace.preparingBody',
    'ready',
    { total: 9 },
    [
      'Lecture des étiquettes des documents de ce jeu de tests (0 document prêt sur 9). Cette opération a lieu une seule fois, en arrière-plan; cette page s’actualise d’elle-même.',
      'Lecture des étiquettes des documents de ce jeu de tests (1 document prêt sur 9). Cette opération a lieu une seule fois, en arrière-plan; cette page s’actualise d’elle-même.',
      'Lecture des étiquettes des documents de ce jeu de tests (2 documents prêts sur 9). Cette opération a lieu une seule fois, en arrière-plan; cette page s’actualise d’elle-même.',
    ],
  ],
];

describe("Test Studio's plurals in French (Canada)", () => {
  it.each(CASES)('formats %s at 0, 1 and 2', (id, plural, values, expected) => {
    expect(FR[id]).toBeDefined();
    const at = [0, 1, 2].map((n) => intl.formatMessage({ id }, { ...values, [plural]: n }));
    expect(at).toEqual(expected);
  });
});
