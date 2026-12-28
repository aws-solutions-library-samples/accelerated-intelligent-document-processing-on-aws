// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The server's `CODE: detail` text and its generic error, worded by `describeApiError`.
 *
 * English is the text exactly as the server sent it; a translation spells the code out as a short
 * label followed by the detail, which stays the server's English. A code that is not in the map, and
 * text with no code, are shown as sent in every language.
 */

import { createIntl, defineMessages, type NoMessageValues } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { onIntlError } from '../../../i18n/LocaleProvider';
import { getErrorMessage } from '../../../utils/errorUtils';
import { describeApiError, describeServerText, extractGraphQLErrorMessage, raisedErrorMessages, UiError } from '../graphql-error';

/** Each known code with the id of its message and a French label, as a fixture fr-CA catalog. */
const CODES: ReadonlyArray<readonly [code: string, id: string, label: string]> = [
  ['BAD_ARGUMENT', 'badArgument', 'Argument non valide'],
  ['INVALID_STATE', 'invalidState', 'État non valide'],
  ['ROLE', 'role', 'Rôle insuffisant'],
  ['ASSIGNEE_NOT_ELIGIBLE', 'assigneeNotEligible', 'Personne assignée non admissible'],
  ['REASON_REQUIRED', 'reasonRequired', 'Motif obligatoire'],
  ['NOT_LEASE_HOLDER', 'notLeaseHolder', 'Prise en charge détenue par une autre personne'],
  ['DRAFT_TOO_LARGE', 'draftTooLarge', 'Brouillon trop volumineux'],
  ['INVALID_ROUTING', 'invalidRouting', 'Acheminement non valide'],
  ['NOT_ELIGIBLE', 'notEligible', 'Non admissible'],
  ['JOB_ACTIVE', 'jobActive', 'Tâche en cours'],
  ['MALWARE_GATE', 'malwareGate', 'Document retenu par l’analyse antivirus'],
  ['PROTECTED_QUEUE', 'protectedQueue', 'File protégée'],
  ['UNKNOWN_QUEUE', 'unknownQueue', 'File inconnue'],
  ['NO_LABEL', 'noLabel', 'Aucune étiquette'],
  ['NOT_IN_SET', 'notInSet', 'Absent de l’ensemble'],
  ['TOO_LARGE', 'tooLarge', 'Trop volumineux'],
  ['BAD_CONFIGURATION', 'badConfiguration', 'Configuration incorrecte'],
  ['JOB_FINISHED', 'jobFinished', 'Tâche terminée'],
  ['QUEUE_EXISTS', 'queueExists', 'La file existe déjà'],
  ['STALE_CYCLE', 'staleCycle', 'Cycle de révision périmé'],
  ['DOCUMENT_NOT_FOUND', 'documentNotFound', 'Document introuvable'],
  ['LEASE_EXPIRED', 'leaseExpired', 'Prise en charge expirée'],
  ['ALREADY_YOURS', 'alreadyYours', 'Déjà à vous'],
  ['CYCLE_CHANGED', 'cycleChanged', 'Cycle de révision modifié'],
  ['ALREADY_REVIEWED', 'alreadyReviewed', 'Déjà révisé'],
  ['ALREADY_CLAIMED', 'alreadyClaimed', 'Déjà pris en charge'],
  ['ANSWERS_INVALID', 'answersInvalid', 'Réponses non valides'],
  ['ANSWERS_TOO_LARGE', 'answersTooLarge', 'Réponses trop volumineuses'],
  ['BAD_QUESTIONNAIRE', 'badQuestionnaire', 'Questionnaire non valide'],
  ['BASELINE_NOT_CONFIGURED', 'baselineNotConfigured', 'Référence d’évaluation non configurée'],
  ['BDA_MODE', 'bdaMode', 'Mode Bedrock Data Automation'],
  ['CAP_REACHED', 'capReached', 'Limite de prises en charge atteinte'],
  ['CASE_KEY', 'caseKey', 'Clé de dossier non admise'],
  ['CASE_TIMED_OUT', 'caseTimedOut', 'Délai du dossier dépassé'],
  ['CASE_UNREADABLE', 'caseUnreadable', 'Dossier illisible'],
  ['CONFIG_UNAVAILABLE', 'configUnavailable', 'Configuration indisponible'],
  ['CONTENT_TOO_LARGE', 'contentTooLarge', 'Contenu trop volumineux'],
  ['CORRECTIONS_NOT_ALLOWED', 'correctionsNotAllowed', 'Corrections non autorisées'],
  ['DOCUMENT_ONLY', 'documentOnly', 'Réservé aux documents'],
  ['DRAFTS_TOO_LARGE', 'draftsTooLarge', 'Brouillons trop volumineux'],
  ['FINALIZING', 'finalizing', 'Finalisation en cours'],
  ['HELD_BY_OTHER', 'heldByOther', 'Détenu par une autre personne'],
  ['INVALID_DMN', 'invalidDmn', 'DMN non valide'],
  ['ITEM_NOT_FOUND', 'itemNotFound', 'Élément de révision introuvable'],
  ['LABELS_BREAK_SCHEMA', 'labelsBreakSchema', 'Étiquettes incompatibles avec le schéma'],
  ['LIVE_ITEM', 'liveItem', 'Élément déjà en révision'],
  ['NOT_ASSIGNED', 'notAssigned', 'Non assigné'],
  ['NOT_A_COMPLETED_REVIEW', 'notACompletedReview', 'Aucune révision terminée'],
  ['NOT_A_MEMBER', 'notAMember', 'Non-membre de la file'],
  ['NOT_CLAIMED', 'notClaimed', 'Non pris en charge'],
  ['NOT_FOUND', 'notFound', 'Introuvable'],
  ['NO_QUESTIONNAIRE', 'noQuestionnaire', 'Aucun questionnaire'],
  ['NO_REVIEW_ITEM', 'noReviewItem', 'Aucun élément de révision'],
  ['NO_REVIEW_PENDING', 'noReviewPending', 'Aucune révision en attente'],
  ['OUT_OF_SCOPE', 'outOfScope', 'Hors de la portée'],
  ['PERSON_REQUIRED', 'personRequired', 'Personne requise'],
  ['QUESTIONNAIRE_NOT_FOUND', 'questionnaireNotFound', 'Questionnaire introuvable'],
  ['QUESTIONNAIRE_REQUIRED', 'questionnaireRequired', 'Questionnaire obligatoire'],
  ['QUESTIONNAIRE_UNAVAILABLE', 'questionnaireUnavailable', 'Questionnaire indisponible'],
  ['QUEUE_CHANGED', 'queueChanged', 'File modifiée'],
  ['QUEUE_FINALIZING', 'queueFinalizing', 'Finalisation de la file en cours'],
  ['QUEUE_MANAGED', 'queueManaged', 'Document géré par une file'],
  ['RESULT_TOO_LARGE', 'resultTooLarge', 'Résultat trop volumineux'],
  ['REVIEW_FINISHED', 'reviewFinished', 'Révision terminée'],
  ['REVIEW_UNAVAILABLE', 'reviewUnavailable', 'Révision indisponible'],
  ['RUN_IN_PROGRESS', 'runInProgress', 'Traitement en cours'],
  ['STALE_ANSWERS', 'staleAnswers', 'Réponses périmées'],
  ['STALE_DRAFT', 'staleDraft', 'Brouillon périmé'],
  ['STALE_EDIT', 'staleEdit', 'Modification périmée'],
  ['UNKNOWN_QUESTIONNAIRE', 'unknownQuestionnaire', 'Questionnaire inconnu'],
];

const FR: Record<string, string> = {
  'common.apiError.failed': 'Impossible de {action} : {error}',
  'common.apiError.internal': 'Une erreur serveur inattendue s’est produite. ID de requête : {requestId}',
  ...Object.fromEntries(CODES.map(([, id, label]) => [`common.apiError.code.${id}`, `${label} : {detail}`])),
};
const english = createIntl({ locale: 'en', defaultLocale: 'en', onError: onIntlError });
const french = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR, onError: onIntlError });

const envelope = (message: string) => ({ errors: [{ message }] });
const SERVER_ERROR = 'An unexpected server error occurred. Request ID: 1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed';
const { action } = defineMessages<{ action: NoMessageValues }>({
  action: { id: 'test.action', defaultMessage: 'do it', description: 'A test phrase.' },
});
const frAction = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  messages: { ...FR, 'test.action': 'faire ceci' },
  onError: onIntlError,
});

describe('describeApiError with a coded server text', () => {
  it.each(CODES)('shows %s exactly as sent under en, and by the string form', (code) => {
    const text = `${code}: the detail {braces} and 'quotes'`;
    expect(describeApiError(envelope(text), 'do it')).toBe(`Failed to do it: ${text}`);
    expect(describeApiError(envelope(text), action, english)).toBe(`Failed to do it: ${text}`);
  });

  it.each(CODES)('labels %s in French and keeps the detail as sent', (code, _id, label) => {
    expect(describeApiError(envelope(`${code}: the Default queue can't be deleted`), action, frAction)).toBe(
      `Impossible de faire ceci : ${label} : the Default queue can't be deleted`,
    );
  });

  it('shows a code the map does not know as sent, in French too', () => {
    expect(describeApiError(envelope('SOMETHING_NEW: it broke'), action, frAction)).toBe(
      'Impossible de faire ceci : SOMETHING_NEW: it broke',
    );
    expect(describeApiError(envelope('SOMETHING_NEW: it broke'), 'do it')).toBe('Failed to do it: SOMETHING_NEW: it broke');
  });

  it('shows text with no code as sent', () => {
    expect(describeApiError(envelope('DynamoDB throttled'), action, frAction)).toBe('Impossible de faire ceci : DynamoDB throttled');
    expect(describeApiError(envelope('role: lower case'), action, frAction)).toBe('Impossible de faire ceci : role: lower case');
    expect(describeApiError(envelope('ROLE:no space'), action, frAction)).toBe('Impossible de faire ceci : ROLE:no space');
  });

  it('words each line of a multi-line message on its own', () => {
    const text = 'BAD_ARGUMENT: first\nplain second line\nPROTECTED_QUEUE: third';
    expect(describeApiError(envelope(text), 'do it')).toBe(`Failed to do it: ${text}`);
    expect(describeApiError(envelope(text), action, frAction)).toBe(
      'Impossible de faire ceci : Argument non valide : first\nplain second line\nFile protégée : third',
    );
  });

  it('keeps BAD_CURSOR for the refused-page-token sentence', () => {
    expect(describeApiError(envelope('BAD_CURSOR: nextToken is not valid'), 'load jobs')).toBe(
      'Could not load jobs: your place in this list is no longer valid. Load the list again from the start.',
    );
  });
});

describe('the generic server error', () => {
  it('is the server text exactly under en', () => {
    expect(describeApiError(envelope(SERVER_ERROR), 'do it')).toBe(`Failed to do it: ${SERVER_ERROR}`);
    expect(describeServerText(SERVER_ERROR)).toBe(SERVER_ERROR);
  });

  it('is a French sentence that keeps the request id under fr-CA', () => {
    expect(describeServerText(SERVER_ERROR, french)).toBe(
      'Une erreur serveur inattendue s’est produite. ID de requête : 1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed',
    );
  });

  it('leaves a different internal-error text alone', () => {
    expect(describeServerText('An unexpected server error occurred.', french)).toBe('An unexpected server error occurred.');
  });
});

describe('extractGraphQLErrorMessage and getErrorMessage, given intl', () => {
  const coded = envelope('PROTECTED_QUEUE: the Default queue cannot be deleted');
  const internal = envelope(SERVER_ERROR);
  const helpers = [
    ['extractGraphQLErrorMessage', extractGraphQLErrorMessage],
    ['getErrorMessage', getErrorMessage],
  ] as const;

  it.each(helpers)('%s words a coded line and the generic error in French under fr-CA', (_name, helper) => {
    expect(helper(coded, french)).toBe('File protégée : the Default queue cannot be deleted');
    expect(helper(new Error('PROTECTED_QUEUE: the Default queue cannot be deleted'), french)).toBe(
      'File protégée : the Default queue cannot be deleted',
    );
    expect(helper(internal, french)).toBe(
      'Une erreur serveur inattendue s’est produite. ID de requête : 1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed',
    );
  });

  it.each(helpers)('%s returns the same text under en as without intl', (_name, helper) => {
    for (const err of [coded, internal, new Error('PROTECTED_QUEUE: x'), 'BAD_ARGUMENT: y']) {
      expect(helper(err, english)).toBe(helper(err));
    }
    expect(helper(coded)).toBe('PROTECTED_QUEUE: the Default queue cannot be deleted');
    expect(helper(internal)).toBe(SERVER_ERROR);
  });

  it.each(helpers)('%s words a UiError once, never as server text', (_name, helper) => {
    // Its text reads like a coded line ("ROLE: …"); worded by its own message only, it is not
    // read again as the server's ROLE code. The fixture has no French for it, so it stays English.
    const err = new UiError(raisedErrorMessages.noIdToken, { client: 'ROLE' });
    expect(helper(err, french)).toBe('ROLE: no Cognito id token available');
    expect(helper(err)).toBe('ROLE: no Cognito id token available');
  });
});
