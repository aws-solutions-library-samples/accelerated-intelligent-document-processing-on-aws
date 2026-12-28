// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it, vi } from 'vitest';

// Recorded in a plain array: the shared test setup resets mock call history before
// each test, and the call under test happens once, when the module is imported.
const { calls } = vi.hoisted(() => ({ calls: [] as Array<{ paths: { vs: string } }> }));
vi.mock('@monaco-editor/react', () => ({
  loader: { config: (c: { paths: { vs: string } }) => calls.push(c) },
}));

import { MONACO_VERSION, monacoVsUrl } from '../monaco-loader-config';

const INSTALLED = JSON.parse(readFileSync(resolve(__dirname, '..', '..', 'node_modules', 'monaco-editor', 'package.json'), 'utf8'))
  .version as string;

describe('the Monaco loader is pointed at the copy served with the UI', () => {
  it('configures the loader once, with a path on the page origin', () => {
    expect(calls).toHaveLength(1);
    const vs = calls[0].paths.vs;
    expect(vs).toBe(monacoVsUrl());
    expect(vs).toMatch(/\/monaco\/[^/]+\/vs$/);
    expect(vs).not.toMatch(/jsdelivr|unpkg|cdn/i);
  });

  it('names the installed editor version in the path', () => {
    expect(MONACO_VERSION).toBe(INSTALLED);
  });

  it('resolves beside index.html in each hosting mode and in development', () => {
    const v = INSTALLED;
    expect(monacoVsUrl('https://d1.cloudfront.net/assets/main-AbCdEf12.js')).toBe(`https://d1.cloudfront.net/monaco/${v}/vs`);
    expect(monacoVsUrl('https://abc.execute-api.us-gov-west-1.amazonaws.com/prod/api/assets/main-AbCdEf12.js')).toBe(
      `https://abc.execute-api.us-gov-west-1.amazonaws.com/prod/api/monaco/${v}/vs`,
    );
    expect(monacoVsUrl('http://localhost:3000/src/monaco-loader-config.ts')).toBe(`http://localhost:3000/monaco/${v}/vs`);
  });
});
