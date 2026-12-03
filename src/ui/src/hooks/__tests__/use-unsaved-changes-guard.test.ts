// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Guarding unsaved edits against in-app navigation.
 *
 * `beforeunload` was already handled and covers only tab close and reload. An
 * in-app route change is not a page unload, so a reviewer who corrected ten fields
 * and clicked a nav link lost all ten with no prompt — which is the case this
 * exists for, and the case the previous handler could never have caught.
 */

import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import useUnsavedChangesGuard from '../use-unsaved-changes-guard';

const clickAnchor = (href: string, init: MouseEventInit = {}) => {
  const a = document.createElement('a');
  a.setAttribute('href', href);
  document.body.appendChild(a);
  const event = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ...init });
  a.dispatchEvent(event);
  a.remove();
  return event;
};

describe('useUnsavedChangesGuard', () => {
  beforeEach(() => {
    window.location.hash = '#/test-studio/sets/ts1/annotate';
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('cancels an in-app navigation when the user declines', () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

    const event = clickAnchor('#/documents');

    expect(window.confirm).toHaveBeenCalledWith('discard?');
    expect(event.defaultPrevented).toBe(true);
  });

  it('lets the navigation through when the user accepts', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

    const event = clickAnchor('#/documents');

    // Both halves matter. Asserting only that the click went through would pass
    // just as well against a hook that never asked — which is the bug.
    expect(confirm).toHaveBeenCalledWith('discard?');
    expect(event.defaultPrevented).toBe(false);
  });

  it('does not prompt when there is nothing unsaved', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderHook(() => useUnsavedChangesGuard(false, 'discard?'));

    const event = clickAnchor('#/documents');

    expect(confirm).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(false);
  });

  it('ignores links that are not in-app routes', () => {
    // An external link or a download leaves this page intact, so there is nothing
    // to protect and a prompt would just be noise.
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

    clickAnchor('https://example.com/docs');
    clickAnchor('#version');

    expect(confirm).not.toHaveBeenCalled();
  });

  it('ignores a modifier-click, which opens a new tab and discards nothing', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

    clickAnchor('#/documents', { metaKey: true });
    clickAnchor('#/documents', { ctrlKey: true });

    expect(confirm).not.toHaveBeenCalled();
  });

  it('does not prompt for a link to where we already are', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

    clickAnchor('#/test-studio/sets/ts1/annotate');

    expect(confirm).not.toHaveBeenCalled();
  });

  it('is actually listening in each of the cases the negative tests rely on', () => {
    // The tests above assert an ABSENCE of prompting, which a hook that listens to
    // nothing satisfies for free. This pins the discriminator: the same setup,
    // with the one thing changed that should make it prompt.
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

    clickAnchor('#/somewhere-else');

    expect(confirm).toHaveBeenCalledTimes(1);
  });

  it('confirms with the latest message, without subscribing again when it changes', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const addListener = vi.spyOn(document, 'addEventListener');
    const { rerender } = renderHook(({ message }) => useUnsavedChangesGuard(true, message), {
      initialProps: { message: 'discard?' },
    });
    rerender({ message: 'discard now?' });

    clickAnchor('#/documents');

    expect(confirm).toHaveBeenCalledWith('discard now?');
    expect(addListener.mock.calls.filter(([type]) => type === 'click')).toHaveLength(1);
  });

  it('stops guarding once unmounted', () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const { unmount } = renderHook(() => useUnsavedChangesGuard(true, 'discard?'));
    unmount();

    const event = clickAnchor('#/documents');

    expect(confirm).not.toHaveBeenCalled();
    expect(event.defaultPrevented).toBe(false);
  });

  describe('with { hashChange: true }', () => {
    const hashChange = (oldHash: string, newHash: string) => {
      const base = `${window.location.origin}${window.location.pathname}`;
      window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL: `${base}${oldHash}`, newURL: `${base}${newHash}` }));
    };

    it('hashchange restores on cancel: puts back the URL the user was on, query included, and tells the router', () => {
      vi.spyOn(window, 'confirm').mockReturnValue(false);
      const pushState = vi.spyOn(window.history, 'pushState');
      const popstate = vi.fn();
      window.addEventListener('popstate', popstate);
      renderHook(() => useUnsavedChangesGuard(true, 'discard?', { hashChange: true }));

      hashChange('#/documents/config/lending?tab=routing', '#/documents');

      expect(window.confirm).toHaveBeenCalledWith('discard?');
      expect(pushState).toHaveBeenCalledWith(null, '', expect.stringMatching(/#\/documents\/config\/lending\?tab=routing$/));
      expect(popstate).toHaveBeenCalledTimes(1);
      window.removeEventListener('popstate', popstate);
    });

    it('lets the hash change stand when the user accepts', () => {
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      const pushState = vi.spyOn(window.history, 'pushState');
      renderHook(() => useUnsavedChangesGuard(true, 'discard?', { hashChange: true }));

      hashChange('#/documents/config/lending', '#/documents');

      expect(window.confirm).toHaveBeenCalledTimes(1);
      expect(pushState).not.toHaveBeenCalled();
    });

    it('no double prompt: the hash change a confirmed click causes is not asked about again', () => {
      const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
      renderHook(() => useUnsavedChangesGuard(true, 'discard?', { hashChange: true }));

      clickAnchor('#/documents');
      hashChange('#/test-studio/sets/ts1/annotate', '#/documents');

      expect(confirm).toHaveBeenCalledTimes(1);

      // A later Back is a new navigation and is asked about.
      hashChange('#/documents', '#/test-studio/sets/ts1/annotate');
      expect(confirm).toHaveBeenCalledTimes(2);
    });

    it('does not listen for hash changes without the option, nor when nothing is unsaved', () => {
      const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
      const { unmount } = renderHook(() => useUnsavedChangesGuard(true, 'discard?'));
      hashChange('#/a', '#/b');
      unmount();
      renderHook(() => useUnsavedChangesGuard(false, 'discard?', { hashChange: true }));
      hashChange('#/a', '#/b');

      expect(confirm).not.toHaveBeenCalled();
    });
  });

  describe('confirmLeave', () => {
    it('asks before a programmatic navigation and returns the answer', () => {
      const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
      const { result } = renderHook(() => useUnsavedChangesGuard(true, 'discard?'));

      expect(result.current()).toBe(false);
      expect(result.current()).toBe(true);
      expect(confirm).toHaveBeenCalledTimes(2);
      expect(confirm).toHaveBeenCalledWith('discard?');
    });

    it('returns true without asking when nothing is unsaved', () => {
      const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
      const { result, rerender } = renderHook(({ dirty }) => useUnsavedChangesGuard(dirty, 'discard?'), {
        initialProps: { dirty: true },
      });
      rerender({ dirty: false });

      expect(result.current()).toBe(true);
      expect(confirm).not.toHaveBeenCalled();
    });
  });
});
