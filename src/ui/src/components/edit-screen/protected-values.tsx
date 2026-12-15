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

// Bounded like the tokenizer's TOKEN_RE: an entity type is at most 40 characters.
const TOKEN = /\[PII_[A-Z][A-Z0-9_]{0,39}?_\d{4,9}\]/;

const messages = defineMessages<{
  showRealValues: NoMessageValues;
  applyEdits: NoMessageValues;
  revealing: NoMessageValues;
  revealedHeader: NoMessageValues;
  revealedBody: NoMessageValues;
  expiredHeader: NoMessageValues;
  expiredBody: NoMessageValues;
  errorHeader: NoMessageValues;
  errorBody: NoMessageValues;
  unresolvedBody: NoMessageValues;
  originalPagesHeader: NoMessageValues;
  originalPageAlt: { readonly page: string };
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
  originalPageAlt: {
    id: 'editScreen.protectedValues.originalPageAlt',
    defaultMessage: 'Original page {page}',
    description: 'Alternative text of an original page image shown while real values are shown. {page} is the page number.',
  },
});

type Json = unknown;
type Status = 'idle' | 'loading' | 'shown' | 'expired' | 'error';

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

/**
 * Apply edits made to the revealed copy onto the tokenized working copy. A field that
 * held a token gets the token the server returns for its new value; any other field
 * gets the edited value as it is.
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
    if (typeof current === 'string' && TOKEN.test(current)) {
      tokenFields.push({ change, previous: current.match(TOKEN)?.[0] ?? '' });
    } else {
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
  const [unresolved, setUnresolved] = useState(false);
  const [busy, setBusy] = useState(false);

  // Another section, or another document, starts hidden.
  useEffect(() => {
    setStatus('idle');
    setRevealed(null);
    setBaseline(null);
    setImages({});
  }, [objectKey, sectionId]);

  const dirty = revealed !== null && JSON.stringify(revealed) !== JSON.stringify(baseline);

  const reveal = useCallback(async () => {
    if (!data) return;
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
      if (result.status !== 'ok') throw new Error(`reveal status ${String(result?.status)}`);
      const content = result.content as Record<string, unknown>;
      setBaseline(content);
      setRevealed(content);
      setImages((result.pageImages as Record<string, string>) ?? {});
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
        const out = parse(r.data?.protectReviewEdits) as { tokens?: string[] } | null;
        if (!out?.tokens || out.tokens.length !== edits.length) throw new Error('edits were not protected');
        return out.tokens;
      });
      setData(next);
      setBaseline(revealed);
      return next;
    } catch {
      setStatus('error');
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
  }, []);

  const hide = useCallback(async () => {
    if ((await apply()) !== null) {
      setStatus('idle');
      setRevealed(null);
      setBaseline(null);
      setImages({});
    }
  }, [apply]);

  const offered = allowed && (hasTokens || status === 'shown');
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
  if (status === 'loading') {
    notice = (
      <Box>
        <Spinner /> <FormattedMessage {...messages.revealing} />
      </Box>
    );
  } else if (status === 'expired') {
    notice = (
      <Alert type="warning" header={<FormattedMessage {...messages.expiredHeader} />}>
        <FormattedMessage {...messages.expiredBody} />
      </Alert>
    );
  } else if (status === 'error') {
    notice = (
      <Alert type="error" header={<FormattedMessage {...messages.errorHeader} />}>
        <FormattedMessage {...messages.errorBody} />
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
    applyPending: apply,
    reset,
  };
};
