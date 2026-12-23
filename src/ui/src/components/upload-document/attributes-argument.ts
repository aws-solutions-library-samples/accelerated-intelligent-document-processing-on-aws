// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/** Shown as code in the attributes help text and error; not translated. */
export const ATTRIBUTES_EXAMPLE = '{"account_id": "ACME-0042"}';

/**
 * The attributes field as the `attributes` argument: the trimmed JSON text, or
 * `undefined` when empty. `null` when it is not a JSON object. The server applies
 * the rules (key pattern, value types, bounds); this only catches what is not an
 * object at all, before any file is sent.
 */
export const attributesArgument = (text: string): string | undefined | null => {
  const trimmed = text.trim();
  if (!trimmed) return undefined;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  } catch {
    return null;
  }
  return trimmed;
};
