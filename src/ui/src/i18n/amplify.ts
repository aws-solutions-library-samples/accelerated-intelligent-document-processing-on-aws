// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { translations } from '@aws-amplify/ui-react';
import { I18n } from 'aws-amplify/utils';
import koSignInOverrides from './amplify.ko.json';
import type { Locale } from './locales';

let registered = false;

/**
 * Corrections laid over Amplify UI's built-in Korean dictionary (`translations.ko`, the same
 * table as its older `kr` key) for the strings the sign-in, password-reset and MFA screens
 * show, read from `amplify.ko.json`. The built-in table has a typo (`사용장 이름` for a given
 * name), joins `중` to the verb (`로그인중`), mixes `-해주세요` with `-하세요`, says `아이디` where
 * the Cognito field is a user name and `회원가입` where the UI creates an account. The entries
 * take the Korean AWS console's wording, which the UI's own Korean (`ko.json`) follows, so
 * the sign-in form reads like the pages behind it. A key not listed there keeps the built-in
 * text; a key in neither table renders Amplify's English, as under `fr-CA`. The table is a
 * JSON file rather than a literal here because the string-debt gate counts every literal in
 * a `.ts` module as untranslated English, and these are the translation.
 */
const KO_SIGN_IN_OVERRIDES: Readonly<Record<string, string>> = koSignInOverrides;

/**
 * Give Amplify UI (the sign-in form) its built-in French and Korean dictionaries. Idempotent:
 * the dictionaries are registered once per page load however many times this runs.
 *
 * `I18n.get` tries the full tag first and then its language subtag, so under `fr-CA` the
 * sign-in form uses this built-in `fr` dictionary. No `fr-CA` override dictionary (Québec
 * terms such as "courriel") is registered; one would be added here, through
 * `I18n.putVocabulariesForLanguage('fr-CA', ...)`, and would layer on top of `fr` by the same
 * lookup. Under `ko` the form uses the built-in `ko` dictionary with `KO_SIGN_IN_OVERRIDES`
 * on top, registered as one table because `putVocabulariesForLanguage` merges into what a
 * language already holds and a second call would only do the same spread. No English
 * dictionary is registered: under `en`, `I18n.get` finds nothing and Amplify's own English
 * defaults render, exactly as before i18n.
 */
export const registerAmplifyVocabularies = (): void => {
  if (registered) return;
  I18n.putVocabulariesForLanguage('fr', translations.fr);
  I18n.putVocabulariesForLanguage('ko', { ...translations.ko, ...KO_SIGN_IN_OVERRIDES });
  registered = true;
};

/**
 * Point Amplify UI at the resolved locale. Must run before the Authenticator first
 * renders, and again on every switch: once any vocabulary exists, `I18n.get` defaults
 * its language to `navigator.language` on first use, so without this a French browser
 * would get a French sign-in form while the app resolved `en` (decision D19 of #1770).
 *
 * `setLanguage` triggers no re-render by itself. The provider's state change re-renders
 * the subtree, which re-runs the Authenticator's `translate()`; a switcher never sits on
 * the sign-in page in this series, so no `key={locale}` remount is needed.
 */
export const applyAmplifyLanguage = (locale: Locale): void => {
  I18n.setLanguage(locale);
};
