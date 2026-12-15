// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The section editor's "Show real values" view, for documents whose values were
// replaced by tokens (the PII Anonymization extension's tokenize-and-restore mode).
//
// The editor's working copy, which every mode saves and autosaves, always holds the
// tokens. The real values live only in this view's own copy, which is never saved:
// an edit made here is converted back to a token by the server (protectReviewEdits)
// and only then written into the working copy, when the reviewer applies the edits
// or turns the view off. The view is offered only to a member of the PiiRevealer
// group, and only when the open section holds a token, so a section with one version
// shows no toggle. The server checks the group, the document's scope and the
// profile again, and records every reveal.
import { Alert, Box, Button, SpaceBetween, Spinner, Toggle } from '@cloudscape-design/components';
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import { generateClient } from '../../api/client-shim';
import { protectReviewEdits, revealProtectedValues } from '../../graphql/generated';
import useUserRole from '../../hooks/use-user-role';

const client = generateClient();

/** The capability group that may see real values. It grants no role on its own. */
export const PII_REVEALER_GROUP = 'PiiRevealer';
/** The roles the reveal operations admit, on top of PII_REVEALER_GROUP. */
export const REVEAL_ROLES = ['Admin', 'Author', 'Reviewer'];

// The tokenizer's TOKEN_RE, character for character: an entity type is at most 40
// characters. protected-values.test.ts reads vault.py and fails if they differ.
export const TOKEN_SOURCE = '\\[PII_[A-Z][A-Z0-9_]{0,39}?_\\d{4,9}\\]';
const TOKEN = new RegExp(TOKEN_SOURCE);
const ONLY_TOKEN = new RegExp(`^\\s*${TOKEN_SOURCE}\\s*$`);
const ALL_TOKENS = new RegExp(TOKEN_SOURCE, 'g');

/** The edits cannot be turned into tokens and never will: retention passed, nothing is stored, or the profile names no provider. */
export class ExpiredValuesError extends Error {
  readonly state: 'expired' | 'unavailable' | 'not_protected';

  constructor(state: 'expired' | 'unavailable' | 'not_protected' = 'expired') {
    super(); // Never shown: the editor shows its expired or unavailable notice instead.
    this.name = 'ExpiredValuesError';
    this.state = state;
  }
}

/**
 * The server restored a value where this view sees no token (a token a model wrote
 * without its brackets, for example), so an edit there cannot be turned back into a
 * token. The same data fails the same way on every retry, so the view is closed.
 */
export class UnrecognisedTokenError extends Error {
  constructor() {
    super(); // Never shown: the editor shows its generic notice instead.
    this.name = 'UnrecognisedTokenError';
  }
}

/**
 * An edit that adds, removes or reshapes something holding a token: rows added to
 * or removed from a list of tokenized values, for example. The revealed copy of that
 * part holds real values throughout, so there is no field-by-field way to turn it
 * back into tokens, and none of the view's edits are applied.
 */
export class StructuralEditError extends Error {
  constructor() {
    super(); // Never shown: the editor maps this class to its own message.
    this.name = 'StructuralEditError';
  }
}

const messages = defineMessages<{
  showRealValues: NoMessageValues;
  applyEdits: NoMessageValues;
  revealing: NoMessageValues;
  revealedHeader: NoMessageValues;
  revealedBody: NoMessageValues;
  expiredHeader: NoMessageValues;
  expiredBody: NoMessageValues;
  unavailableHeader: NoMessageValues;
  unavailableBody: NoMessageValues;
  notProtectedBody: NoMessageValues;
  errorHeader: NoMessageValues;
  errorBody: NoMessageValues;
  structuralBody: NoMessageValues;
  applyFailedHeader: NoMessageValues;
  applyFailedBody: NoMessageValues;
  editsDiscardedBody: NoMessageValues;
  unresolvedBody: NoMessageValues;
  originalPagesHeader: NoMessageValues;
  originalPageAlt: { readonly page: string };
  pagesOmitted: { readonly omitted: number };
  applyBeforeSwitching: NoMessageValues;
}>({
  showRealValues: {
    id: 'editScreen.protectedValues.showRealValues',
    defaultMessage: 'Show real values',
    description:
      "Toggle in the header of the edit page's section editor, shown only to a user allowed to see real values and only when the section holds PII tokens. Switches the fields and page images from tokens such as [PII_NAME_0001] to the original values.",
  },
  applyEdits: {
    id: 'editScreen.protectedValues.applyEdits',
    defaultMessage: 'Apply edits',
    description:
      'Button beside the Show real values toggle. Converts the edits made while real values are shown back to tokens and applies them to the section, which then saves as usual.',
  },
  revealing: {
    id: 'editScreen.protectedValues.revealing',
    defaultMessage: 'Loading real values',
    description: 'Spinner text while the real values of a tokenized section are fetched.',
  },
  revealedHeader: {
    id: 'editScreen.protectedValues.revealedHeader',
    defaultMessage: 'Real values are shown',
    description: 'Header of the notice above the fields while real values are shown in place of PII tokens.',
  },
  revealedBody: {
    id: 'editScreen.protectedValues.revealedBody',
    defaultMessage:
      'Opening this view was recorded. Edits you make here are turned back into tokens when you choose Apply edits or turn real values off; real values are never saved.',
    description: 'Body of the notice shown while real values are shown in place of PII tokens.',
  },
  expiredHeader: {
    id: 'editScreen.protectedValues.expiredHeader',
    defaultMessage: 'Real values are no longer available',
    description: "Header of the warning shown when a tokenized document's real values have passed their retention period.",
  },
  unavailableHeader: {
    id: 'editScreen.protectedValues.unavailableHeader',
    defaultMessage: 'Real values are not available',
    description: 'Header of the warning shown when no real values are stored for a tokenized document.',
  },
  unavailableBody: {
    id: 'editScreen.protectedValues.unavailableBody',
    defaultMessage:
      'No real values are stored for this document: they passed their retention period, or were never stored. The fields show tokens.',
    description:
      "Body of the warning shown when no real values are stored for a tokenized document; the two causes cannot be told apart once the document's records are gone.",
  },
  notProtectedBody: {
    id: 'editScreen.protectedValues.notProtectedBody',
    defaultMessage: "Showing real values is not set up for this document's configuration profile, so the fields show tokens.",
    description:
      "Notice shown when a reviewer turns on Show real values but the document's configuration profile has no value_protection section naming the PII tokenizer.",
  },
  expiredBody: {
    id: 'editScreen.protectedValues.expiredBody',
    defaultMessage: "This document's real values were removed when their retention period ended. The fields show tokens.",
    description: "Body of the warning shown when a tokenized document's real values have passed their retention period.",
  },
  errorHeader: {
    id: 'editScreen.protectedValues.errorHeader',
    defaultMessage: 'Real values could not be shown',
    description: 'Header of the error shown when fetching real values, or converting edits back to tokens, failed.',
  },
  errorBody: {
    id: 'editScreen.protectedValues.errorBody',
    defaultMessage: 'Nothing was changed. Try again, or ask an administrator to check your access.',
    description: 'Body of the error shown when fetching real values, or converting edits back to tokens, failed.',
  },
  applyFailedHeader: {
    id: 'editScreen.protectedValues.applyFailedHeader',
    defaultMessage: 'Your edits could not be turned into tokens',
    description:
      'Header of the error shown, above the fields that still show real values, when converting the edits made there back to tokens failed (for example the service was briefly unavailable).',
  },
  applyFailedBody: {
    id: 'editScreen.protectedValues.applyFailedBody',
    defaultMessage: 'Nothing was saved, and your edits are kept here. Choose Apply edits to try again.',
    description: 'Body of the error shown when converting edits made to real values back to tokens failed. The edits are still on screen.',
  },
  editsDiscardedBody: {
    id: 'editScreen.protectedValues.editsDiscardedBody',
    defaultMessage: 'The edits you made while real values were shown were not applied, and trying again will not apply them.',
    description:
      'Line added to the notice when Apply edits failed for a reason a retry cannot fix (retention passed, nothing stored, value protection not set up, or a value the view cannot turn back into a token), so the typed edits were discarded.',
  },
  structuralBody: {
    id: 'editScreen.protectedValues.structuralBody',
    defaultMessage:
      'Rows or fields holding tokens were added or removed while real values were shown, so none of the edits made there were applied. Add or remove rows with real values turned off, then turn them on to edit the values.',
    description:
      'Body of the error shown when edits made while real values were shown added or removed rows (or other structure) holding PII tokens, which cannot be converted back to tokens.',
  },
  unresolvedBody: {
    id: 'editScreen.protectedValues.unresolvedBody',
    defaultMessage: 'Some fields hold a token that could not be restored, so they show the token.',
    description: 'Extra line in the real-values notice when a model altered a token and it could not be matched to a value.',
  },
  originalPagesHeader: {
    id: 'editScreen.protectedValues.originalPagesHeader',
    defaultMessage: 'Original pages',
    description: 'Heading above the original page images shown while real values are shown.',
  },
  applyBeforeSwitching: {
    id: 'editScreen.protectedValues.applyBeforeSwitching',
    defaultMessage: 'Choose Apply edits before opening another section, so your edits to the real values are kept.',
    description:
      'Reason shown on the disabled Section menu of the edit page while edits made in the Show real values view have not been applied yet.',
  },
  pagesOmitted: {
    id: 'editScreen.protectedValues.pagesOmitted',
    defaultMessage:
      '{omitted, plural, one {# more page has} other {# more pages have}} no original image here: the view shows originals for at most 200 pages.',
    description:
      'Line under the original page images when the section has more pages than the real-values view returns originals for. {omitted} is the number of pages left out.',
  },
  originalPageAlt: {
    id: 'editScreen.protectedValues.originalPageAlt',
    defaultMessage: 'Original page {page}',
    description: 'Alternative text of an original page image shown while real values are shown. {page} is the page number.',
  },
});

type Json = unknown;
type Status = 'idle' | 'loading' | 'shown' | 'expired' | 'unavailable' | 'not_protected' | 'error' | 'structural';

export const containsToken = (value: Json): boolean => {
  if (typeof value === 'string') return TOKEN.test(value);
  if (Array.isArray(value)) return value.some(containsToken);
  if (value && typeof value === 'object') return Object.values(value as Record<string, Json>).some(containsToken);
  return false;
};

const parse = (raw: unknown): Json => (typeof raw === 'string' ? JSON.parse(raw) : raw);

interface Change {
  path: (string | number)[];
  value: Json;
}

/** Leaf-level differences between two JSON trees, as paths into the second. */
export const leafChanges = (before: Json, after: Json, path: (string | number)[] = []): Change[] => {
  if (Array.isArray(before) && Array.isArray(after) && before.length === after.length) {
    return after.flatMap((v, i) => leafChanges(before[i], v, [...path, i]));
  }
  if (before && after && typeof before === 'object' && typeof after === 'object' && !Array.isArray(before) && !Array.isArray(after)) {
    const b = before as Record<string, Json>;
    const a = after as Record<string, Json>;
    const keys = new Set([...Object.keys(b), ...Object.keys(a)]);
    return [...keys].flatMap((k) => leafChanges(b[k], a[k], [...path, k]));
  }
  return JSON.stringify(before) === JSON.stringify(after) ? [] : [{ path, value: after }];
};

const getAt = (node: Json, path: (string | number)[]): Json =>
  path.reduce<Json>((cur, key) => (cur && typeof cur === 'object' ? (cur as Record<string | number, Json>)[key] : undefined), node);

const setAt = (node: Json, path: (string | number)[], value: Json): Json => {
  if (path.length === 0) return value;
  const [head, ...rest] = path;
  const copy: Record<string | number, Json> | Json[] = Array.isArray(node) ? [...node] : { ...((node as Record<string, Json>) ?? {}) };
  (copy as Record<string | number, Json>)[head] = setAt((copy as Record<string | number, Json>)[head], rest, value);
  return copy;
};

const escapeRegExp = (text: string): string => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/**
 * For a field that holds text around one or more tokens: the token each restored
 * spelling replaced, read by aligning the tokenized text with the revealed text.
 * Null when they do not align.
 */
export const restoredSpellings = (tokenized: string, revealed: string): Map<string, string> | null => {
  const tokens = tokenized.match(ALL_TOKENS) ?? [];
  const literals = tokenized.split(ALL_TOKENS);
  const pattern = new RegExp(`^${literals.map(escapeRegExp).join('(.+?)')}$`, 's');
  const match = pattern.exec(revealed);
  if (!match) return null;
  const spellings = new Map<string, string>();
  tokens.forEach((token, i) => spellings.set(match[i + 1], token));
  return spellings;
};

/**
 * The new text of a field that held text around tokens, with every restored spelling
 * turned back into its token, or null when a restored spelling did not survive the
 * edit intact (it was corrected or removed), so the field has to be tokenized whole.
 */
const swapBackToTokens = (tokenized: string, revealedBefore: Json, edited: string): string | null => {
  if (typeof revealedBefore !== 'string') return null;
  const spellings = restoredSpellings(tokenized, revealedBefore);
  if (!spellings) return null;
  const occurrences = (text: string, part: string): number => text.split(part).length - 1;
  let out = edited;
  // Longest first, so a spelling that contains another is swapped whole.
  for (const spelling of [...spellings.keys()].sort((a, b) => b.length - a.length)) {
    if (!out.includes(spelling)) return null;
    // More occurrences than the revealed text held means some are ordinary text
    // (a short name inside a new word); swapping all of them would put a token there.
    if (occurrences(out, spelling) > occurrences(revealedBefore, spelling)) return null;
    out = out.split(spelling).join(spellings.get(spelling) as string);
  }
  return out;
};

/**
 * Apply edits made to the revealed copy onto the tokenized working copy. A field that
 * held only a token gets the token the server returns for its new value. A field that
 * held text around tokens keeps its tokens where the restored spellings are unchanged,
 * and is otherwise tokenized whole. Any other field gets the edited value as it is.
 * Adding, removing or reshaping anything that held a token raises
 * StructuralEditError, and nothing is applied.
 */
export const applyRevealedEdits = async (
  tokenized: Record<string, unknown>,
  revealedBaseline: Json,
  revealed: Json,
  protect: (edits: { value: string; previous: string }[]) => Promise<string[]>,
): Promise<Record<string, unknown>> => {
  const changes = leafChanges(revealedBaseline, revealed);
  const tokenFields: { change: Change; previous: string }[] = [];
  let next: Json = tokenized;
  for (const change of changes) {
    const current = getAt(tokenized, change.path);
    const reshaped = typeof current !== 'string' || (change.value !== null && typeof change.value === 'object');
    if (containsToken(current) && reshaped) throw new StructuralEditError();
    if (typeof current === 'string' && TOKEN.test(current)) {
      const edited = change.value == null ? '' : String(change.value);
      const swapped = ONLY_TOKEN.test(current) ? null : swapBackToTokens(current, getAt(revealedBaseline, change.path), edited);
      if (swapped !== null) {
        next = setAt(next, change.path, swapped);
      } else {
        tokenFields.push({ change, previous: current.match(TOKEN)?.[0] ?? '' });
      }
    } else {
      // The edit is written as typed only where the server restored nothing: if the
      // revealed copy differs from the working copy here, it held something this
      // view does not recognise as a token, and writing the edit would save the
      // real value. Refuse instead; nothing is applied.
      if (JSON.stringify(getAt(revealedBaseline, change.path)) !== JSON.stringify(current)) {
        throw new UnrecognisedTokenError();
      }
      next = setAt(next, change.path, change.value);
    }
  }
  if (tokenFields.length > 0) {
    const tokens = await protect(
      tokenFields.map(({ change, previous }) => ({ value: change.value == null ? '' : String(change.value), previous })),
    );
    tokenFields.forEach(({ change }, i) => {
      next = setAt(next, change.path, change.value == null || change.value === '' ? change.value : tokens[i]);
    });
  }
  return next as Record<string, unknown>;
};

export interface ProtectedValuesView {
  /** The toggle and Apply button for the editor header, or null when not offered. */
  controls: React.ReactNode;
  /** The notice above the fields, or null. */
  notice: React.ReactNode;
  /** Whether the fields and pages show real values. */
  shown: boolean;
  data: Record<string, unknown> | null;
  setData: (next: Record<string, unknown>) => void;
  /** The original page images, when real values are shown. */
  originalPages: React.ReactNode;
  /** Why the section may not change now: edits made to real values are not applied. */
  blocksSectionChange: string | null;
  /** Edits made to real values that are not yet in the working copy. */
  pendingEdits: boolean;
  /**
   * The last attempt to turn those edits into tokens failed. A retry is the
   * reviewer's (Apply edits), so an autosave timer must not keep re-trying.
   */
  applyFailed: boolean;
  /**
   * Apply pending edits before a save: the updated working copy to save, or null when
   * they could not be turned into tokens (save nothing then).
   */
  applyPending: () => Promise<Record<string, unknown> | null>;
  /** Drop the view and any edits in it, as a discard of the section does. */
  reset: () => void;
}

export const useProtectedValues = ({
  objectKey,
  sectionId,
  data,
  setData,
  pageIds,
  readOnly,
}: {
  objectKey: string;
  sectionId: string | null;
  data: Record<string, unknown> | null;
  setData: (next: Record<string, unknown>) => void;
  pageIds: string[];
  readOnly: boolean;
}): ProtectedValuesView => {
  const intl = useIntl();
  // A role hook that reports no groups (still loading, or a test's stub) is "not allowed".
  const groups: string[] = useUserRole()?.groups ?? [];
  // The server requires a review role as well as the group; offering the view without
  // one would only produce a refusal.
  const allowed = groups.includes(PII_REVEALER_GROUP) && REVEAL_ROLES.some((role) => groups.includes(role));
  const hasTokens = useMemo(() => containsToken(data), [data]);
  const [status, setStatus] = useState<Status>('idle');
  const [baseline, setBaseline] = useState<Json>(null);
  const [revealed, setRevealed] = useState<Record<string, unknown> | null>(null);
  const [images, setImages] = useState<Record<string, string>>({});
  const [imagesOmitted, setImagesOmitted] = useState(0);
  const [unresolved, setUnresolved] = useState(false);
  const [busy, setBusy] = useState(false);
  // Converting the edits back to tokens failed for a reason a retry can fix; the
  // view and its edits stay, with an error above them.
  const [applyFailed, setApplyFailed] = useState(false);
  // Apply edits failed in a way no retry fixes, so the view closed and its edits
  // were dropped; the notice says so.
  const [editsDiscarded, setEditsDiscarded] = useState(false);

  // Another section, or another document, starts hidden.
  useEffect(() => {
    setStatus('idle');
    setRevealed(null);
    setBaseline(null);
    setImages({});
    setApplyFailed(false);
    setEditsDiscarded(false);
  }, [objectKey, sectionId]);

  const dirty = revealed !== null && JSON.stringify(revealed) !== JSON.stringify(baseline);

  const reveal = useCallback(async () => {
    if (!data) return;
    setEditsDiscarded(false);
    setStatus('loading');
    try {
      const r = await client.graphql({
        query: revealProtectedValues,
        variables: { objectKey, content: JSON.stringify(data), pageIds },
      });
      const result = parse(r.data?.revealProtectedValues) as Record<string, unknown> | null;
      if (!result || result.status === 'expired') {
        setStatus('expired');
        return;
      }
      if (result.status === 'unavailable' || result.status === 'not_protected') {
        setStatus(result.status);
        return;
      }
      if (result.status !== 'ok') throw new Error(`reveal status ${String(result?.status)}`);
      const content = result.content as Record<string, unknown>;
      setBaseline(content);
      setRevealed(content);
      setImages((result.pageImages as Record<string, string>) ?? {});
      setImagesOmitted(Number(result.pageImagesOmitted) || 0);
      setUnresolved(((result.detokenization as { status?: string } | null)?.status ?? 'complete') !== 'complete');
      setStatus('shown');
    } catch {
      setStatus('error');
    }
  }, [data, objectKey, pageIds]);

  /**
   * Turn the edits made to real values into tokens and write them into the working
   * copy. Resolves the updated working copy (the current one when nothing is
   * pending), or null when the server refused or failed, in which case nothing
   * changed.
   */
  const apply = useCallback(async (): Promise<Record<string, unknown> | null> => {
    if (!data || revealed === null || !dirty) return data;
    setBusy(true);
    try {
      const next = await applyRevealedEdits(data, baseline, revealed, async (edits) => {
        const r = await client.graphql({ query: protectReviewEdits, variables: { objectKey, edits: JSON.stringify(edits) } });
        const out = parse(r.data?.protectReviewEdits) as { status?: string; tokens?: string[] } | null;
        // None of these can succeed on a retry: the view is withdrawn and the working
        // copy keeps its tokens.
        if (out?.status === 'expired' || out?.status === 'unavailable' || out?.status === 'not_protected') {
          throw new ExpiredValuesError(out.status);
        }
        if (out?.status !== 'ok' || !out.tokens || out.tokens.length !== edits.length) {
          throw new Error('edits were not protected');
        }
        return out.tokens;
      });
      setData(next);
      setBaseline(revealed);
      setApplyFailed(false);
      return next;
    } catch (e) {
      if (e instanceof ExpiredValuesError) {
        setStatus(e.state);
        setEditsDiscarded(true);
      } else if (e instanceof StructuralEditError) setStatus('structural');
      // Deterministic: a retry would fail identically, so close the view.
      else if (e instanceof UnrecognisedTokenError) {
        setStatus('error');
        setEditsDiscarded(true);
      }
      // Anything else (a throttled or failed call) may succeed on a retry, so the
      // reviewer's edits stay on screen instead of being dropped with the view.
      else setApplyFailed(true);
      return null;
    } finally {
      setBusy(false);
    }
  }, [baseline, data, dirty, objectKey, revealed, setData]);

  const reset = useCallback(() => {
    setStatus('idle');
    setRevealed(null);
    setBaseline(null);
    setImages({});
    setApplyFailed(false);
    setEditsDiscarded(false);
  }, []);

  const hide = useCallback(async () => {
    if ((await apply()) !== null) {
      setStatus('idle');
      setRevealed(null);
      setBaseline(null);
      setImages({});
    }
  }, [apply]);

  // Once the server has said the profile names no provider, the toggle can do nothing.
  const offered = allowed && status !== 'not_protected' && (hasTokens || status === 'shown');
  const shown = status === 'shown' && revealed !== null;

  const controls = offered ? (
    <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
      <Toggle checked={shown} disabled={status === 'loading' || busy} onChange={({ detail }) => void (detail.checked ? reveal() : hide())}>
        <FormattedMessage {...messages.showRealValues} />
      </Toggle>
      {status === 'loading' && <Spinner />}
      {shown && !readOnly && (
        <Button disabled={!dirty} loading={busy} onClick={() => void apply()}>
          <FormattedMessage {...messages.applyEdits} />
        </Button>
      )}
    </SpaceBetween>
  ) : null;

  let notice: React.ReactNode = null;
  const discarded = editsDiscarded ? <FormattedMessage {...messages.editsDiscardedBody} /> : null;
  if (status === 'loading') {
    notice = (
      <Box>
        <Spinner /> <FormattedMessage {...messages.revealing} />
      </Box>
    );
  } else if (status === 'unavailable') {
    notice = (
      <Alert type="warning" header={<FormattedMessage {...messages.unavailableHeader} />}>
        <SpaceBetween size="xxs">
          <FormattedMessage {...messages.unavailableBody} />
          {discarded}
        </SpaceBetween>
      </Alert>
    );
  } else if (status === 'not_protected') {
    notice = (
      <Alert type="info">
        <SpaceBetween size="xxs">
          <FormattedMessage {...messages.notProtectedBody} />
          {discarded}
        </SpaceBetween>
      </Alert>
    );
  } else if (status === 'expired') {
    notice = (
      <Alert type="warning" header={<FormattedMessage {...messages.expiredHeader} />}>
        <SpaceBetween size="xxs">
          <FormattedMessage {...messages.expiredBody} />
          {discarded}
        </SpaceBetween>
      </Alert>
    );
  } else if (status === 'error' && editsDiscarded) {
    notice = (
      <Alert type="error" header={<FormattedMessage {...messages.applyFailedHeader} />}>
        <FormattedMessage {...messages.editsDiscardedBody} />
      </Alert>
    );
  } else if (status === 'error' || status === 'structural') {
    notice = (
      <Alert type="error" header={<FormattedMessage {...messages.errorHeader} />}>
        <FormattedMessage {...(status === 'structural' ? messages.structuralBody : messages.errorBody)} />
      </Alert>
    );
  } else if (shown && applyFailed) {
    notice = (
      <Alert type="error" header={<FormattedMessage {...messages.applyFailedHeader} />}>
        <FormattedMessage {...messages.applyFailedBody} />
      </Alert>
    );
  } else if (shown) {
    notice = (
      <Alert type="info" header={<FormattedMessage {...messages.revealedHeader} />}>
        <SpaceBetween size="xxs">
          <FormattedMessage {...messages.revealedBody} />
          {unresolved && <FormattedMessage {...messages.unresolvedBody} />}
        </SpaceBetween>
      </Alert>
    );
  }

  const originalPages =
    shown && Object.keys(images).length > 0 ? (
      <SpaceBetween size="s">
        <Box variant="h4">
          <FormattedMessage {...messages.originalPagesHeader} />
        </Box>
        {pageIds
          .filter((id) => images[id])
          .map((id) => (
            <FormattedMessage key={id} {...messages.originalPageAlt} values={{ page: id }}>
              {(alt) => <img src={images[id]} alt={String(alt)} style={{ width: '100%', border: '1px solid #e9ebed' }} />}
            </FormattedMessage>
          ))}
        {imagesOmitted > 0 && (
          <Box color="text-body-secondary">
            <FormattedMessage {...messages.pagesOmitted} values={{ omitted: imagesOmitted }} />
          </Box>
        )}
      </SpaceBetween>
    ) : null;

  return {
    controls,
    notice,
    shown,
    data: shown ? revealed : data,
    setData: (next) => (shown ? setRevealed(next) : setData(next)),
    originalPages,
    // Switching section resets this view, so unapplied edits would be lost silently.
    blocksSectionChange: shown && dirty ? intl.formatMessage(messages.applyBeforeSwitching) : null,
    pendingEdits: shown && dirty,
    applyFailed: shown && applyFailed,
    applyPending: apply,
    reset,
  };
};
