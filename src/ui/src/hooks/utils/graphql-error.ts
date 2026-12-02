// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { createIntl, defineMessages, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

/**
 * Extract a human-readable error message from whatever shape Amplify / AppSync
 * threw at us.
 *
 * Amplify's GraphQL client throws an object like:
 *
 *   { errors: [
 *       { message: "Not Authorized to access subscribeFeature on type Mutation",
 *         path: ["subscribeFeature"],
 *         ... },
 *       ...
 *     ],
 *     data: null,
 *   }
 *
 * Passing that through `String(e)` or `new Error(String(e))` yields the
 * useless string `"[object Object]"`, which is what users saw in red error
 * banners. This helper drills into the common shapes and returns a sensible
 * multi-line message; falls back to `JSON.stringify` as a last resort so the
 * UI never shows `[object Object]` again.
 */
export function extractGraphQLErrorMessage(err: unknown): string {
  // Native Error or anything with a usable .message
  if (err instanceof Error && err.message) {
    return err.message;
  }

  if (typeof err === 'string') {
    return err;
  }

  if (err && typeof err === 'object') {
    const anyErr = err as {
      errors?: Array<{ message?: string; errorType?: string; path?: unknown[] }>;
      message?: string;
    };

    // Amplify GraphQL error envelope — most common path.
    if (Array.isArray(anyErr.errors) && anyErr.errors.length > 0) {
      const messages = anyErr.errors.map((e) => e?.message).filter((m): m is string => typeof m === 'string' && m.length > 0);
      if (messages.length > 0) {
        return messages.join('\n');
      }
    }

    // Single-message fallback (e.g., a plain { message: '...' }).
    if (typeof anyErr.message === 'string' && anyErr.message.length > 0) {
      return anyErr.message;
    }

    // Last-resort JSON so the UI at least shows the shape rather than "[object Object]".
    try {
      return JSON.stringify(err);
    } catch {
      /* fall through */
    }
  }

  // English on purpose: it stands where the server's own text goes.
  return 'Unknown error';
}

/**
 * True when the API refused the call because the CALLER lacks permission.
 *
 * The REST client throws the dispatcher's body verbatim and discards the HTTP
 * status, so `errorType: "Unauthorized"` is the only reliable signal — the marker
 * the dispatcher sets both for its own group check and for a resolver's
 * `PermissionError`.
 *
 * Two things about the message arm, which is a fallback for resolvers that raise a
 * bare error and rely on the dispatcher's message-prefix mapping.
 *
 * The `access denied` substring is a **forward-looking** guard, not a current
 * dependency. The configuration and sync resolvers report an out-of-scope
 * configuration version **in band**, as HTTP 200 with a body whose message begins
 * "Access denied:", and that wording is the only thing identifying it — but
 * `rest-client.ts` throws only when `!response.ok`, so an in-band denial comes back
 * as `data` and never reaches this function, and none of this helper's six call
 * sites is a configuration or sync path. Everything that does throw today carries an
 * `errorType`. Keep the arm for the resolver that raises a bare message and relies on
 * the dispatcher's prefix mapping; do not claim anything currently depends on it.
 *
 * ⚠️ The same substring also matches a **server-side** IAM failure. A denial of
 * `get_file_contents_resolver`'s *own* execution role, the bucket policy or the KMS
 * key is a server defect no role of the user's can fix, and S3's own wording for it
 * is literally "Access Denied" — so telling the user to ask an administrator for a
 * role would be confidently wrong. Two things keep the two apart. That resolver no
 * longer returns S3's message (it answers "This deployment could not read the
 * requested file", with the S3 detail in its log), and the message arm here is
 * skipped whenever the envelope names an error type that is not an authorization
 * one: an explicit type is better evidence than a substring of prose. A server-side
 * S3 failure carries `errorType: "InternalError"`, so it takes the type arm.
 *
 * What the resolver DOES send as an authorization refusal is its bucket allow-list
 * check — `PermissionError` -> HTTP 403 `errorType: "Unauthorized"`, so it reaches
 * FILE_ACCESS_DENIED_MESSAGE below. That copy names a role because the reachable
 * case is a caller whose groups do not cover the operation; the allow-list case
 * needs an `s3Uri` naming a bucket outside the deployment, which this UI never
 * builds.
 */
const AUTH_ERROR_TYPES = new Set(['Unauthorized', 'Forbidden']);

export function isAuthorizationError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const envelope = err as {
    errors?: Array<{ message?: string; errorType?: string }>;
    errorType?: string;
    message?: string;
  };
  const candidates = [...(Array.isArray(envelope.errors) ? envelope.errors : []), envelope];
  return candidates.some((e) => {
    // Only `Unauthorized` is emitted by the backend today; `Forbidden` is carried
    // for the dispatcher's documented message-prefix contract, not because
    // anything sets it.
    if (e?.errorType && AUTH_ERROR_TYPES.has(e.errorType)) return true;
    // A stated non-authorization type wins over the prose. `InternalError` is the
    // case that matters (see above); any other explicit type is equally not ours.
    if (e?.errorType) return false;
    const text = (e?.message ?? '').toLowerCase();
    return text.startsWith('unauthorized') || text.startsWith('forbidden') || text.includes('access denied');
  });
}

/**
 * True for a request that never got an answer: the REST client wraps a rejected
 * `fetch` (the browser's "Failed to fetch") as `errorType: 'NetworkError'`. Nothing
 * reached the server, so a background refresh can simply try again.
 */
export function isNetworkError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const errors = (err as { errors?: Array<{ errorType?: string }> }).errors;
  return Array.isArray(errors) && errors.some((e) => e?.errorType === 'NetworkError');
}

/**
 * True when the API refused a page token (`nextToken`) as a bad argument.
 *
 * Page tokens are sealed and bound to the caller and the listing, and they expire,
 * so a token issued before an upgrade, an hour ago, or for another listing is
 * refused with `BAD_CURSOR` rather than restarting the listing silently. The page
 * can then offer to load the list again from the start.
 */
const REFUSED_PAGE_TOKEN = /\bBAD_CURSOR\b/;

export function isRefusedPageToken(err: unknown): boolean {
  if (err === undefined || err === null) return false;
  return REFUSED_PAGE_TOKEN.test(extractGraphQLErrorMessage(err));
}

/**
 * The message to show the user for a failed call, with permission failures given
 * copy they can act on.
 *
 * Interpolating the server's text was actively unhelpful for a 403: the banner read
 * `Failed to list documents (Unauthorized): Unauthorized: listDocuments requires
 * one of [...]`, which names Cognito groups the reader has no way to grant
 * themselves and does not say what to do. Several viewers went further and offered
 * "Please try again", which for an authorization failure is advice that can never
 * work. `action` names what was being attempted, in the user's terms — "list
 * documents", "load this document".
 */
/**
 * What the file viewers show when the content reads are refused.
 *
 * One string, shared, because the four viewers each had their own "Failed to load
 * X. Please try again." and fixing one of them would have left the others giving
 * advice that cannot work.
 */
export const fileAccessMessages = defineMessages<{ denied: NoMessageValues }>({
  denied: {
    id: 'common.fileAccess.denied',
    defaultMessage: 'You do not have permission to view this file. If your account is new, ask an administrator to assign it a role.',
    description: 'Shown where a file or page image could not be loaded because the user lacks permission to read it.',
  },
});

/** The same message in English, written once: the export manifest records it, and tests compare with it. */
export const FILE_ACCESS_DENIED_MESSAGE = String(fileAccessMessages.denied.defaultMessage);

/** The two sentences `describeApiError` words, written once for both of its forms. */
const apiErrorMessages = defineMessages<{
  permissionDenied: { readonly action: string };
  pageTokenRefused: { readonly action: string };
  failed: { readonly action: string; readonly error: string };
}>({
  pageTokenRefused: {
    id: 'common.apiError.pageTokenRefused',
    defaultMessage: 'Could not {action}: your place in this list is no longer valid. Load the list again from the start.',
    description:
      'Error shown when the server refused the token that continues a list (for example one issued before an upgrade, or more than an hour ago). {action} is an infinitive verb phrase from another message, such as "load jobs".',
  },
  permissionDenied: {
    id: 'common.apiError.permissionDenied',
    defaultMessage: 'You do not have permission to {action}. If your account is new, ask an administrator to assign it a role.',
    description:
      'Error shown when the server refused a call because the user lacks permission. {action} is an infinitive verb phrase from another message, such as "load jobs".',
  },
  failed: {
    id: 'common.apiError.failed',
    defaultMessage: 'Failed to {action}: {error}',
    description:
      'Error shown when a call to the server failed. {action} is an infinitive verb phrase from another message, such as "load jobs"; {error} is the text the server sent, shown as it is.',
  },
});

/** Words the English form, for the screens not translated yet. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/** The sentence in English, for a screen not translated yet: `action` is an English phrase. */
export function describeApiError(err: unknown, action: string): string;
/** The sentence in the UI's language: `action` is a phrase message, worded with `intl` like the sentence around it. */
export function describeApiError(
  err: unknown,
  action: TypedMessageDescriptor<NoMessageValues>,
  intl: Pick<IntlShape, 'formatMessage'>,
): string;
export function describeApiError(
  err: unknown,
  action: string | TypedMessageDescriptor<NoMessageValues>,
  intl: Pick<IntlShape, 'formatMessage'> = englishIntl,
): string {
  const phrase = typeof action === 'string' ? action : intl.formatMessage(action);
  if (isRefusedPageToken(err)) {
    return intl.formatMessage(apiErrorMessages.pageTokenRefused, { action: phrase });
  }
  if (isAuthorizationError(err)) {
    return intl.formatMessage(apiErrorMessages.permissionDenied, { action: phrase });
  }
  return intl.formatMessage(apiErrorMessages.failed, { action: phrase, error: extractGraphQLErrorMessage(err) });
}
