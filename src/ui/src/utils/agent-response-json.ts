// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Finds the result object in an agent's chat reply.
 *
 * This mirrors `find_agent_response_json` and `is_valid_agent_response` in
 * `lib/idp_common_pkg/idp_common/agents/common/response_utils.py`. The two are
 * measured against the same fixture table, `__tests__/agent-response-json.fixtures.json`,
 * by `__tests__/agent-response-json.test.ts` here and by
 * `scripts/tests/test_agent_response_json_mirror.py` for the server, so a change to
 * either rule that is not matched in the other fails on one side.
 *
 * A reply may hold prose before or after the JSON, a code fence around it, earlier
 * drafts, and JSON-looking text such as a quoted log event. Every `{` is tried as the
 * start of a JSON object: the matching `}` is found with string literals and their
 * escapes skipped, so a brace inside a string value does not end the object early, and
 * the candidate is then parsed with `JSON.parse`, which only parses. An object that
 * parses is skipped over whole, so the objects nested in it are not candidates of their
 * own. The last object that is a valid result wins.
 */

/** The response types the result format defines and the chat renders. */
export const RESPONSE_TYPES = ['text', 'table', 'plotData'] as const;

/**
 * How many `{` positions that do not start a JSON object the scan tries before it gives
 * up, as on the server: the bound matters only for a pathological reply.
 */
export const MAX_FAILED_DECODES = 1000;

export interface FoundAgentResponse {
  /** The result object. */
  value: Record<string, unknown>;
  /** Index of its opening `{` in the reply. */
  start: number;
  /** Index just past its closing `}` in the reply. */
  end: number;
}

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const isListOfObjects = (value: unknown): boolean => Array.isArray(value) && value.every(isPlainObject);

/**
 * Whether `candidate` is a result in the agents' result format: an object whose
 * `responseType` is one of `RESPONSE_TYPES` and which carries the fields that type is
 * rendered from. `text` needs a string `content`; `table` a non-empty list of header
 * objects `headers` and a list of row objects `rows`, at the top level or inside a
 * `tableData` object; `plotData` a Chart.js `data` object holding a non-empty `datasets`
 * list.
 */
export const isValidAgentResponse = (candidate: unknown): candidate is Record<string, unknown> => {
  if (!isPlainObject(candidate)) return false;
  const { responseType } = candidate;
  if (!(RESPONSE_TYPES as readonly unknown[]).includes(responseType)) return false;
  if (responseType === 'text') return typeof candidate.content === 'string';
  if (responseType === 'table') {
    const table = isPlainObject(candidate.tableData) ? candidate.tableData : candidate;
    const { headers } = table;
    return Array.isArray(headers) && headers.length > 0 && isListOfObjects(headers) && isListOfObjects(table.rows);
  }
  if (responseType === 'plotData') {
    const { data } = candidate;
    if (!isPlainObject(data)) return false;
    return Array.isArray(data.datasets) && data.datasets.length > 0;
  }
  return false;
};

/**
 * The index of the `}` that closes the object opened at `start`, skipping string
 * literals, or -1 when the braces never balance.
 */
const matchingBrace = (text: string, start: number): number => {
  let depth = 0;
  let inString = false;
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i];
    if (inString) {
      if (ch === '\\') {
        i += 1; // the escaped character, which may be a quote
      } else if (ch === '"') {
        inString = false;
      }
    } else if (ch === '"') {
      inString = true;
    } else if (ch === '{') {
      depth += 1;
    } else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return i;
    }
  }
  return -1;
};

/** Every top-level JSON object in `text`, in order, with its span. */
const jsonObjects = (text: string): FoundAgentResponse[] => {
  const objects: FoundAgentResponse[] = [];
  let failures = 0;
  let index = text.indexOf('{');
  while (index !== -1) {
    const close = matchingBrace(text, index);
    let value: unknown;
    let parsed = false;
    if (close !== -1) {
      try {
        value = JSON.parse(text.slice(index, close + 1));
        parsed = true;
      } catch {
        parsed = false;
      }
    }
    if (!parsed) {
      failures += 1;
      if (failures > MAX_FAILED_DECODES) break;
      index = text.indexOf('{', index + 1);
    } else {
      if (isPlainObject(value)) objects.push({ value, start: index, end: close + 1 });
      index = text.indexOf('{', close + 1);
    }
  }
  return objects;
};

/**
 * The last JSON object in `text` that `isValidAgentResponse` accepts, with its span, or
 * `null` when no object in the reply is a valid result.
 */
export const findAgentResponseJson = (text: unknown): FoundAgentResponse | null => {
  if (typeof text !== 'string') return null;
  const valid = jsonObjects(text).filter((found) => isValidAgentResponse(found.value));
  return valid.length > 0 ? valid[valid.length - 1] : null;
};

/**
 * The reply with the found object removed, and with the code fence around it removed
 * too when the object is the whole body of a fence, trimmed.
 */
export const textAroundAgentResponse = (text: string, found: FoundAgentResponse): string => {
  let before = text.slice(0, found.start);
  let after = text.slice(found.end);
  const fenceOpen = /```[a-zA-Z]*\s*$/.exec(before);
  const fenceClose = /^\s*```/.exec(after);
  if (fenceOpen && fenceClose) {
    before = before.slice(0, fenceOpen.index);
    after = after.slice(fenceClose[0].length);
  }
  return [before.trim(), after.trim()].filter((part) => part.length > 0).join('\n\n');
};
