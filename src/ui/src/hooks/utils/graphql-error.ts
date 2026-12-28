// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  createIntl,
  defineMessages,
  type IntlShape,
  type MessageDescriptor,
  type NoMessageValues,
  type TypedMessageDescriptor,
} from 'react-intl';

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
 *
 * With `intl`, the text is for the screen, in the UI's language: a `UiError` is worded with
 * `wordedWith`, and the server's text through `describeServerText` (its codes and its generic
 * error). Without `intl`, the text is as raised or as sent, English: the form a caller that reads
 * a code out of it, or matches it, needs.
 */
export function extractGraphQLErrorMessage(err: unknown, intl?: Pick<IntlShape, 'formatMessage'>): string {
  if (!intl) return errorTextAsSent(err);
  return err instanceof UiError ? err.wordedWith(intl) : describeServerText(errorTextAsSent(err), intl);
}

/** The text of an error as raised or as the server sent it. */
function errorTextAsSent(err: unknown): string {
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

/**
 * An error the UI's own code raises where `intl` does not reach, such as an API module: it
 * carries its message, and the code that shows it words it in the UI's language, through
 * `extractGraphQLErrorMessage`, `describeApiError` or `getErrorMessage` given `intl`. Its
 * `message` is the English, for the log and for a screen not translated yet.
 */
export class UiError extends Error {
  readonly descriptor: MessageDescriptor;
  readonly values: Readonly<Record<string, string | number>> | undefined;

  constructor(descriptor: MessageDescriptor, values?: Readonly<Record<string, string | number>>) {
    super(englishIntl.formatMessage(descriptor, values));
    this.descriptor = descriptor;
    this.values = values;
  }

  /** The message in the language of `intl`. */
  wordedWith(intl: Pick<IntlShape, 'formatMessage'>): string {
    return intl.formatMessage(this.descriptor, this.values);
  }
}

/**
 * The errors several API modules raise themselves, for `UiError`. Each English is the text the
 * error has always had; a name in it (`{operation}`, `{client}`) is code and stays as it is.
 */
export const raisedErrorMessages = defineMessages<{
  noResult: { readonly operation: string };
  noDocument: { readonly operation: string };
  noData: { readonly operation: string };
  noPayload: { readonly operation: string };
  noIdToken: { readonly client: string };
  noRun: NoMessageValues;
}>({
  noResult: {
    id: 'common.apiError.noResult',
    defaultMessage: '{operation} returned no result',
    description:
      'Error shown when the server answered a call with no result and no error of its own, alone or after "Failed to <action>:". {operation} is the name of the API operation, such as listDocumentHistory; keep it as it is.',
  },
  noDocument: {
    id: 'common.apiError.noDocument',
    defaultMessage: '{operation} returned no document',
    description:
      'Error shown when the server answered a claim or a release of a review with no document and no error of its own, in the list of reviews that could not be claimed or released. {operation} is the name of the API operation, such as claimReview; keep it as it is.',
  },
  noData: {
    id: 'common.apiError.noData',
    defaultMessage: '{operation} returned no data',
    description:
      'Error shown when the server answered the saving of edits with no data and no error of its own, alone or after "Failed to <action>:". {operation} is the name of the API operation, such as saveDocumentSectionEdits; keep it as it is.',
  },
  noPayload: {
    id: 'common.apiError.noPayload',
    defaultMessage: '{operation} returned no payload',
    description:
      'Error shown when the server answered a subscription change of an extension with nothing and no error of its own. {operation} is the name of the API operation, such as subscribeFeature; keep it as it is.',
  },
  noIdToken: {
    id: 'common.apiError.noIdToken',
    defaultMessage: '{client}: no Cognito id token available',
    description:
      'Error shown when a call could not be sent because the browser holds no sign-in token, as when the session has ended; signing in again fixes it. {client} is the name of the module that sends the call (restClient, streamClient); keep it as it is. Cognito is the Amazon sign-in service.',
  },
  noRun: {
    id: 'common.apiError.noRun',
    defaultMessage: 'No run returned from the server',
    description:
      'Error in the extension Terraform dialog when the server answered the start or the reading of a Terraform run (an install, update or uninstall of the extension) with no run and gave no reason.',
  },
});

/**
 * One message per error code the server puts before its text (`CODE: detail`), keyed by the code as
 * sent. English is the code and the detail exactly as sent, so the English screen is unchanged; a
 * translation spells the code out as a short label followed by the detail, which stays the server's
 * English. A code that is not here is shown as sent, in every language. `BAD_CURSOR` is not here:
 * `describeApiError` words it first, as a refused page token.
 */
const apiErrorCodeMessages = defineMessages<Record<string, { readonly detail: string }>>({
  BAD_ARGUMENT: {
    id: 'common.apiError.code.badArgument',
    defaultMessage: 'BAD_ARGUMENT: {detail}',
    description:
      "Error text the server sent as the code BAD_ARGUMENT followed by a detail, shown in the message for a failed call. The code means a request argument is missing or not valid. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  INVALID_STATE: {
    id: 'common.apiError.code.invalidState',
    defaultMessage: 'INVALID_STATE: {detail}',
    description:
      "Error text the server sent as the code INVALID_STATE followed by a detail, shown in the message for a failed call. The code means the item is not in a state that allows the action. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  ROLE: {
    id: 'common.apiError.code.role',
    defaultMessage: 'ROLE: {detail}',
    description:
      "Error text the server sent as the code ROLE followed by a detail, shown in the message for a failed call. The code means the role of the user does not allow the action. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  ASSIGNEE_NOT_ELIGIBLE: {
    id: 'common.apiError.code.assigneeNotEligible',
    defaultMessage: 'ASSIGNEE_NOT_ELIGIBLE: {detail}',
    description:
      "Error text the server sent as the code ASSIGNEE_NOT_ELIGIBLE followed by a detail, shown in the message for a failed call. The code means the person chosen as assignee cannot take the item. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  REASON_REQUIRED: {
    id: 'common.apiError.code.reasonRequired',
    defaultMessage: 'REASON_REQUIRED: {detail}',
    description:
      "Error text the server sent as the code REASON_REQUIRED followed by a detail, shown in the message for a failed call. The code means the action needs a reason and none was given. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  NOT_LEASE_HOLDER: {
    id: 'common.apiError.code.notLeaseHolder',
    defaultMessage: 'NOT_LEASE_HOLDER: {detail}',
    description:
      "Error text the server sent as the code NOT_LEASE_HOLDER followed by a detail, shown in the message for a failed call. The code means the user does not hold the claim on the review item. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  DRAFT_TOO_LARGE: {
    id: 'common.apiError.code.draftTooLarge',
    defaultMessage: 'DRAFT_TOO_LARGE: {detail}',
    description:
      "Error text the server sent as the code DRAFT_TOO_LARGE followed by a detail, shown in the message for a failed call. The code means the draft being saved is over the size limit. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  INVALID_ROUTING: {
    id: 'common.apiError.code.invalidRouting',
    defaultMessage: 'INVALID_ROUTING: {detail}',
    description:
      "Error text the server sent as the code INVALID_ROUTING followed by a detail, shown in the message for a failed call. The code means the routing rules sent are not valid. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  NOT_ELIGIBLE: {
    id: 'common.apiError.code.notEligible',
    defaultMessage: 'NOT_ELIGIBLE: {detail}',
    description:
      "Error text the server sent as the code NOT_ELIGIBLE followed by a detail, shown in the message for a failed call. The code means the item or document is not eligible for the action. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  JOB_ACTIVE: {
    id: 'common.apiError.code.jobActive',
    defaultMessage: 'JOB_ACTIVE: {detail}',
    description:
      "Error text the server sent as the code JOB_ACTIVE followed by a detail, shown in the message for a failed call. The code means a bulk review job is still running. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  PROTECTED_QUEUE: {
    id: 'common.apiError.code.protectedQueue',
    defaultMessage: 'PROTECTED_QUEUE: {detail}',
    description:
      "Error text the server sent as the code PROTECTED_QUEUE followed by a detail, shown in the message for a failed call. The code means the review queue is protected, such as the Default queue, and cannot be changed this way. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  UNKNOWN_QUEUE: {
    id: 'common.apiError.code.unknownQueue',
    defaultMessage: 'UNKNOWN_QUEUE: {detail}',
    description:
      "Error text the server sent as the code UNKNOWN_QUEUE followed by a detail, shown in the message for a failed call. The code means the review queue named does not exist. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  NO_LABEL: {
    id: 'common.apiError.code.noLabel',
    defaultMessage: 'NO_LABEL: {detail}',
    description:
      "Error text the server sent as the code NO_LABEL followed by a detail, shown in the message for a failed call. The code means the section has no labels in the test set. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  NOT_IN_SET: {
    id: 'common.apiError.code.notInSet',
    defaultMessage: 'NOT_IN_SET: {detail}',
    description:
      "Error text the server sent as the code NOT_IN_SET followed by a detail, shown in the message for a failed call. The code means the document is not in the test set. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  TOO_LARGE: {
    id: 'common.apiError.code.tooLarge',
    defaultMessage: 'TOO_LARGE: {detail}',
    description:
      "Error text the server sent as the code TOO_LARGE followed by a detail, shown in the message for a failed call. The code means the content is over the size limit. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  BAD_CONFIGURATION: {
    id: 'common.apiError.code.badConfiguration',
    defaultMessage: 'BAD_CONFIGURATION: {detail}',
    description:
      "Error text the server sent as the code BAD_CONFIGURATION followed by a detail, shown in the message for a failed call. The code means the deployment is misconfigured. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  JOB_FINISHED: {
    id: 'common.apiError.code.jobFinished',
    defaultMessage: 'JOB_FINISHED: {detail}',
    description:
      "Error text the server sent as the code JOB_FINISHED followed by a detail, shown in the message for a failed call. The code means the bulk review job has already finished. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  QUEUE_EXISTS: {
    id: 'common.apiError.code.queueExists',
    defaultMessage: 'QUEUE_EXISTS: {detail}',
    description:
      "Error text the server sent as the code QUEUE_EXISTS followed by a detail, shown in the message for a failed call. The code means a review queue with this id already exists. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  STALE_CYCLE: {
    id: 'common.apiError.code.staleCycle',
    defaultMessage: 'STALE_CYCLE: {detail}',
    description:
      "Error text the server sent as the code STALE_CYCLE followed by a detail, shown in the message for a failed call. The code means the review item has a newer review cycle. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  DOCUMENT_NOT_FOUND: {
    id: 'common.apiError.code.documentNotFound',
    defaultMessage: 'DOCUMENT_NOT_FOUND: {detail}',
    description:
      "Error text the server sent as the code DOCUMENT_NOT_FOUND followed by a detail, shown in the message for a failed call. The code means the document no longer exists. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  LEASE_EXPIRED: {
    id: 'common.apiError.code.leaseExpired',
    defaultMessage: 'LEASE_EXPIRED: {detail}',
    description:
      "Error text the server sent as the code LEASE_EXPIRED followed by a detail, shown in the message for a failed call. The code means the claim of the user on the review item expired. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  ALREADY_YOURS: {
    id: 'common.apiError.code.alreadyYours',
    defaultMessage: 'ALREADY_YOURS: {detail}',
    description:
      "Error text the server sent as the code ALREADY_YOURS followed by a detail, shown in the message for a failed call. The code means the review item is already claimed by the same user. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  CYCLE_CHANGED: {
    id: 'common.apiError.code.cycleChanged',
    defaultMessage: 'CYCLE_CHANGED: {detail}',
    description:
      "Error text the server sent as the code CYCLE_CHANGED followed by a detail, shown in the message for a failed call. The code means the document has a newer review cycle. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
  ALREADY_REVIEWED: {
    id: 'common.apiError.code.alreadyReviewed',
    defaultMessage: 'ALREADY_REVIEWED: {detail}',
    description:
      "Error text the server sent as the code ALREADY_REVIEWED followed by a detail, shown in the message for a failed call. The code means the document is already reviewed. English shows the code itself, as stored, so the UI reads like the API and the CLI; a translation spells it out as a short readable label followed by {detail}. {detail} is the server's own English sentence, shown as it is.",
  },
});

/** The server's generic text for an unexpected error, which carries the id its log lines are found by. */
const INTERNAL_ERROR_TEXT = /^An unexpected server error occurred\. Request ID: (.+)$/;

/** A line of server text that starts with a code: `CODE: detail`. */
const CODED_LINE = /^([A-Z][A-Z_]+): (.*)$/;

const serverErrorMessages = defineMessages<{ internal: { readonly requestId: string } }>({
  internal: {
    id: 'common.apiError.internal',
    defaultMessage: 'An unexpected server error occurred. Request ID: {requestId}',
    description:
      'Error text the server sends when a call failed for a reason it does not describe, shown in the message for a failed call. {requestId} is the id the support team finds the failure in the logs by; keep it as it is.',
  },
});

/**
 * The server's own text for a failed call, with the codes and the generic error it is known to send worded in
 * the UI's language. Each line is read on its own, because several errors are joined with line breaks. A line
 * that does not start with a known code, or is not the generic error, is returned as it is. In English every
 * line comes back as it was sent.
 */
export function describeServerText(text: string, intl: Pick<IntlShape, 'formatMessage'> = englishIntl): string {
  return text
    .split('\n')
    .map((line) => {
      const internal = INTERNAL_ERROR_TEXT.exec(line);
      if (internal) return intl.formatMessage(serverErrorMessages.internal, { requestId: internal[1] });
      const coded = CODED_LINE.exec(line);
      return coded && Object.hasOwn(apiErrorCodeMessages, coded[1])
        ? intl.formatMessage(apiErrorCodeMessages[coded[1]], { detail: coded[2] })
        : line;
    })
    .join('\n');
}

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
  return intl.formatMessage(apiErrorMessages.failed, { action: phrase, error: extractGraphQLErrorMessage(err, intl) });
}
