// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Discovery's counted messages in French (Canada), as the catalog writes them, at 0, 1 and 2:
 * French puts 0 and 1 in the `one` form. Every other argument is shown as «name», and the
 * no-break spaces the catalog puts before French punctuation are read as spaces.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import fr from '../../../i18n/fr-CA.json';

const english = en as Record<string, { defaultMessage: string }>;
const french = fr as Record<string, { message: string }>;

const inFrench = (id: string, values: Record<string, string | number>): string => {
  const intl = createIntl({
    locale: 'fr-CA',
    messages: { [id]: french[id].message },
    onError: (error) => {
      throw error;
    },
  });
  return intl.formatMessage({ id, defaultMessage: english[id].defaultMessage }, values).replace(/[\u00a0\u202f]/g, ' ');
};

describe('Discovery counted messages in French (Canada)', () => {
  it.each([
    ['discovery.job.sourceDocuments', {}, ['0 document', '1 document', '2 documents']],
    ['discovery.multiDoc.sourceDocuments', {}, ['0 document', '1 document', '2 documents']],
    [
      'discovery.job.clusterDescription',
      { clusterId: '«clusterId»' },
      ['Groupe «clusterId» — 0 document', 'Groupe «clusterId» — 1 document', 'Groupe «clusterId» — 2 documents'],
    ],
    [
      'discovery.job.hintHeader',
      { className: 'Invoice' },
      [
        'Cet échantillon semble contenir 0 enregistrement « Invoice »',
        'Cet échantillon semble contenir 1 enregistrement « Invoice »',
        'Cet échantillon semble contenir 2 enregistrements « Invoice »',
      ],
    ],
    ['discovery.multiDoc.clustersFailed', {}, ['0 groupe en échec', '1 groupe en échec', '2 groupes en échec']],
    ['discovery.multiDoc.pageSizeOption', {}, ['0 travail', '1 travail', '2 travaux']],
    ['discovery.panel.pageSizeOption', {}, ['0 travail', '1 travail', '2 travaux']],
    [
      'discovery.panel.creatingJobs',
      {},
      ['Création de 0 travail de découverte…', 'Création de 1 travail de découverte…', 'Création de 2 travaux de découverte…'],
    ],
    [
      'discovery.panel.recordsInSample',
      {},
      ['0 enregistrement dans l’échantillon', '1 enregistrement dans l’échantillon', '2 enregistrements dans l’échantillon'],
    ],
    [
      'discovery.panel.startDiscoverySections',
      {},
      ['Lancer la découverte (0 section)', 'Lancer la découverte (1 section)', 'Lancer la découverte (2 sections)'],
    ],
    [
      'discovery.pdfPageSelector.previewHeading',
      {},
      ['📄 Aperçu du document (0 page)', '📄 Aperçu du document (1 page)', '📄 Aperçu du document (2 pages)'],
    ],
    ['discovery.pdfPageSelector.rangeSize', {}, ['(0 page)', '(1 page)', '(2 pages)']],
  ])('%s', (id, values, expected) => {
    expect([0, 1, 2].map((count) => inFrench(id, { ...values, count }))).toEqual(expected);
  });
});
