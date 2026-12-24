// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The empty-section notice names the structure controls only where the editor offers
 * them (#1325), and otherwise keeps pointing at Re-extract and the JSON Editor tab.
 */

import { describe, expect, it } from 'vitest';

import { emptyHintMessage } from '../test-set-editor-slots';

describe('the empty-section hint', () => {
  it.each([
    [true, true, true, 'editScreen.testSetSlots.emptyHintPerSectionControls'],
    [true, true, false, 'editScreen.testSetSlots.emptyHintPerSection'],
    [true, false, true, 'editScreen.testSetSlots.emptyHintSingleControls'],
    [true, false, false, 'editScreen.testSetSlots.emptyHintSingle'],
    [false, true, true, 'editScreen.testSetSlots.emptyHintMerge'],
  ])('class %s, several sections %s, controls offered %s: %s', (hasClass, perSection, editable, id) => {
    expect(emptyHintMessage(hasClass, perSection, editable).id).toBe(id);
  });
});
