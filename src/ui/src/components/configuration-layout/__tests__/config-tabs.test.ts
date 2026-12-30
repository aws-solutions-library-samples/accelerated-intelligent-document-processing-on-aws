// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The configuration page's tab as its URL holds it: `?tab=`, left out for the default
 * Workflow tab, and `?section=` for Processing Settings only. A tab change keeps the
 * query keys that are not a tab's own, such as `?highlight=`.
 */
import { describe, expect, it } from 'vitest';

import { CONFIG_TABS, DEFAULT_CONFIG_TAB, configTabSearch, isConfigTab, readConfigTab } from '../config-tabs';

describe('readConfigTab', () => {
  it.each([
    ['', 'workflow', null, null],
    ['?tab=workflow', 'workflow', null, 'workflow'],
    ['?tab=routing', 'routing', null, 'routing'],
    ['?tab=configuration&section=ocr', 'configuration', 'ocr', 'configuration'],
    ['?tab=routing&section=ocr', 'routing', null, 'routing'],
    ['?tab=configuration&section=', 'configuration', null, 'configuration'],
    ['?tab=nonsense', 'workflow', null, 'nonsense'],
    ['?highlight=Invoice', 'workflow', null, null],
  ])('reads %j as tab %s, section %s', (search, tab, section, requested) => {
    expect(readConfigTab(search)).toEqual({ tab, section, requested });
  });
});

describe('configTabSearch', () => {
  it.each([
    ['', 'routing', {}, '?tab=routing'],
    ['?tab=routing', 'workflow', {}, ''],
    ['?tab=workflow', 'configuration', { section: 'ocr' }, '?tab=configuration&section=ocr'],
    ['?tab=configuration&section=ocr', 'routing', {}, '?tab=routing'],
    ['?tab=configuration&section=ocr', 'configuration', {}, '?tab=configuration'],
    ['?tab=configuration&section=ocr', 'configuration', { section: null }, '?tab=configuration'],
    ['?tab=extraction-schema&highlight=Invoice', 'routing', { section: 'ocr' }, '?tab=routing&highlight=Invoice'],
    ['?highlight=Invoice', 'workflow', {}, '?highlight=Invoice'],
  ] as const)('from %j to %s %j is %j', (search, tab, options, expected) => {
    expect(configTabSearch(search, tab, options)).toBe(expected);
  });
});

it('opens on the Workflow tab, the first tab', () => {
  expect(DEFAULT_CONFIG_TAB).toBe('workflow');
  expect(CONFIG_TABS[0]).toBe('workflow');
  expect(isConfigTab('prompt-preview')).toBe(false);
  expect(isConfigTab(null)).toBe(false);
});
