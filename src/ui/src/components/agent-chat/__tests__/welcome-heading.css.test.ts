// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Agent Chat welcome heading wraps without its lines overlapping (review of PR 1, C6).
 * At 2rem, a fixed line height from the page styles drew a wrapped second line over the
 * first (« Bienvenue dans le Clavardage avec l’agent / compagnon »); the heading's own rule
 * sets a unitless line height, which scales with its font size, in the chat and in the
 * Quick Start widget, whose smaller heading inherits it.
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const css = fs.readFileSync(path.join(HERE, '..', 'AgentChatLayout.css'), 'utf8');

/** The declarations of the first rule whose selector is exactly `selector`. */
const rule = (selector: string): string => {
  const start = css.indexOf(`${selector} {`);
  expect(start, `${selector} has a rule`).toBeGreaterThanOrEqual(0);
  return css.slice(start, css.indexOf('}', start));
};

describe('the welcome heading', () => {
  it('has a unitless line height, so a wrapped heading keeps its lines apart', () => {
    expect(rule('.welcome-text h2')).toMatch(/line-height:\s*1\.\d+;/);
  });
});
