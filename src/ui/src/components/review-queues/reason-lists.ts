// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The keys of a queue's accepted and reroute reasons. A key is what routing rules test
// as `review_reason`, so it is stable: it is derived from the label when a reason is
// added, and stays as it was saved. The backend's rule is REASON_KEY_PATTERN in
// review_queues/queue_defs.py.

/** The backend's reason key rule. */
export const REASON_KEY_PATTERN = /^[a-z0-9][a-z0-9_]{0,63}$/;

const MAX_KEY_LENGTH = 64;
const FALLBACK_KEY = 'reason';

/**
 * A reason key derived from its label: accents dropped, lower case, anything that is not
 * a letter or digit turned into `_`, runs collapsed, trimmed of `_`, cut to 64 characters.
 * "Reroute to Fraud team" → "reroute_to_fraud_team"; a label with no letters or digits → "reason".
 */
export const reasonKeyFromLabel = (label: string): string => {
  const key = label
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, MAX_KEY_LENGTH)
    .replace(/_+$/g, '');
  return key || FALLBACK_KEY;
};

/** `key`, or `key_2`, `key_3`, … : the first that is not in `existing`, kept within 64 characters. */
export const uniqueKey = (key: string, existing: Iterable<string>): string => {
  const taken = new Set(existing);
  if (!taken.has(key)) return key;
  for (let n = 2; ; n += 1) {
    const suffix = `_${n}`;
    const candidate = `${key.slice(0, MAX_KEY_LENGTH - suffix.length)}${suffix}`;
    if (!taken.has(candidate)) return candidate;
  }
};
