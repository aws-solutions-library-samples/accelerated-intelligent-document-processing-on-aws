// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A reason key derived from its label follows the backend's key rule
 * (REASON_KEY_PATTERN in review_queues/queue_defs.py), whatever the label holds, and a
 * new key never collides with one already in the list.
 */
import { describe, expect, it } from 'vitest';

import { REASON_KEY_PATTERN, reasonKeyFromLabel, uniqueKey } from '../reason-lists';

describe('reasonKeyFromLabel', () => {
  it.each([
    ['Reroute to Fraud team', 'reroute_to_fraud_team'],
    ['Équipe de fraude', 'equipe_de_fraude'],
    ['  Needs -- a second   look!  ', 'needs_a_second_look'],
    ['A/B & C', 'a_b_c'],
    ['2nd review', '2nd_review'],
    ['', 'reason'],
    ['!!!', 'reason'],
    ['日本語', 'reason'],
  ])('%j → %j', (label, key) => {
    expect(reasonKeyFromLabel(label)).toBe(key);
    expect(REASON_KEY_PATTERN.test(key)).toBe(true);
  });

  it('cuts a long label to 64 characters, with no trailing _', () => {
    const key = reasonKeyFromLabel(`${'a'.repeat(63)} b`);
    expect(key).toBe('a'.repeat(63));
    expect(reasonKeyFromLabel('x'.repeat(100))).toHaveLength(64);
  });
});

describe('uniqueKey', () => {
  it('keeps a key that is free', () => {
    expect(uniqueKey('fraud_team', ['other'])).toBe('fraud_team');
  });

  it('appends _2, _3, … to a key already taken', () => {
    expect(uniqueKey('fraud_team', ['fraud_team'])).toBe('fraud_team_2');
    expect(uniqueKey('fraud_team', ['fraud_team', 'fraud_team_2'])).toBe('fraud_team_3');
  });

  it('stays within 64 characters when it appends a number', () => {
    const long = 'k'.repeat(64);
    const key = uniqueKey(long, [long]);
    expect(key).toHaveLength(64);
    expect(key.endsWith('_2')).toBe(true);
    expect(REASON_KEY_PATTERN.test(key)).toBe(true);
  });
});
