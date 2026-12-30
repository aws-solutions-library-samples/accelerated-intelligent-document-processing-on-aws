// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Helpers for the keyboard drag of the schema builder's attribute list in jsdom, which measures every
 * box as zero: `stubItemRects` gives the list's items rectangles one below the other, and
 * `dragHandle` finds an item's drag handle by the attribute or rule name.
 */
import { screen } from '@testing-library/react';
import { vi } from 'vitest';

const ITEM = 'div[style*="margin-bottom: 12px"]';

/** Returns a function that undoes the stubs. */
export const stubItemRects = (): (() => void) => {
  const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    // The wrapper of one item of the list is the only element with this margin.
    const items = Array.from(document.querySelectorAll<HTMLElement>(ITEM));
    const index = items.indexOf(this as HTMLElement);
    const top = index < 0 ? 0 : index * 100;
    const height = index < 0 ? 0 : 80;
    return { x: 0, y: top, top, left: 0, right: 300, bottom: top + height, width: 300, height, toJSON: () => ({}) } as DOMRect;
  });
  // jsdom has no scrollIntoView, which dnd-kit's keyboard sensor calls.
  Object.defineProperty(Element.prototype, 'scrollIntoView', { value: vi.fn(), writable: true, configurable: true });
  return () => rect.mockRestore();
};

export const dragHandle = (name: string): HTMLElement => {
  const item = screen.getByText(name).closest(ITEM) as HTMLElement;
  return item.querySelector('[role="button"][aria-describedby]') as HTMLElement;
};

/**
 * Every text dnd-kit's live region (`role="status"`, `aria-live="assertive"`) showed since this call.
 * The region holds one text at a time and dnd-kit announces "over" right after "picked up", so a test
 * reads the history rather than the latest text.
 */
export const listenToAnnouncements = (): (() => string[]) => {
  const heard: string[] = [];
  const observer = new MutationObserver(() => {
    const text = document.querySelector('[role="status"][aria-live="assertive"]')?.textContent;
    if (text && heard[heard.length - 1] !== text) heard.push(text);
  });
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  return () => heard;
};
