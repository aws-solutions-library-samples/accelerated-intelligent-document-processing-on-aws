// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The client mirror of the server's result search, measured against the shared fixture
 * table.
 *
 * `scripts/tests/test_agent_response_json_mirror.py` asserts the Python authority
 * (`find_agent_response_json` in `idp_common/agents/common/response_utils.py`) over the
 * same table, so a change to either rule that is not matched in the other fails on one
 * side. The table includes the recorded French reply that pull request #3160 committed,
 * and replies whose strings hold `{` and `}`, which the chat's earlier brace count read as
 * the end of the object, so the table or chart did not render.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

import { findAgentResponseJson, isValidAgentResponse, textAroundAgentResponse } from '../agent-response-json';
import fixtures from './agent-response-json.fixtures.json';

const REPO_ROOT = join(__dirname, '..', '..', '..', '..', '..');

interface Case {
  name: string;
  reply?: string;
  replyFile?: string;
  expected: Record<string, unknown> | null;
}

const replyOf = (c: Case): string => c.reply ?? readFileSync(join(REPO_ROOT, c.replyFile as string), 'utf-8');

describe('findAgentResponseJson', () => {
  it.each((fixtures.cases as Case[]).map((c) => [c.name, c] as const))('%s', (_name, c) => {
    const found = findAgentResponseJson(replyOf(c));
    expect(found ? found.value : null).toEqual(c.expected);
  });

  it('covers the recorded reply and enough shapes to be worth trusting', () => {
    // A fixture table that shrinks is a check that quietly stops checking.
    expect((fixtures.cases as Case[]).some((c) => c.replyFile)).toBe(true);
    expect(fixtures.cases.length).toBeGreaterThanOrEqual(16);
  });

  it('reports the span of the object it found', () => {
    const reply = 'Before {"responseType": "text", "content": "a } b"} after';
    const found = findAgentResponseJson(reply);
    expect(found && reply.slice(found.start, found.end)).toBe('{"responseType": "text", "content": "a } b"}');
  });

  it('does not search a value that is not a string', () => {
    expect(findAgentResponseJson(null)).toBeNull();
    expect(findAgentResponseJson({ responseType: 'text', content: 'x' })).toBeNull();
  });
});

describe('isValidAgentResponse', () => {
  it.each(fixtures.validity as [unknown, boolean][])('%j is valid: %s', (candidate, valid) => {
    expect(isValidAgentResponse(candidate)).toBe(valid);
  });
});

describe('textAroundAgentResponse', () => {
  it('drops the code fence the object was the body of', () => {
    const reply = 'Here it is:\n\n```json\n{"responseType": "text", "content": "x"}\n```\n\nDone.';
    const found = findAgentResponseJson(reply);
    expect(found && textAroundAgentResponse(reply, found)).toBe('Here it is:\n\nDone.');
  });

  it('is empty when the reply is the object alone', () => {
    const reply = '{"responseType": "text", "content": "x"}';
    const found = findAgentResponseJson(reply);
    expect(found && textAroundAgentResponse(reply, found)).toBe('');
  });
});
