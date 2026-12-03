// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Confirm before in-app navigation discards unsaved edits.
 *
 * `beforeunload` covers closing the tab or reloading, and nothing more — an
 * in-app route change is not a page unload, so a reviewer who corrected ten
 * fields and then clicked a nav link lost all ten silently, with no prompt and no
 * toast.
 *
 * React Router's `useBlocker` would be the right tool and is not available here:
 * it requires a data router (`createHashRouter` / `createBrowserRouter`), and the
 * app mounts a plain `<HashRouter>`. Switching router styles to guard one form is
 * not a trade worth making, so this intercepts the click instead.
 *
 * Capture phase on `document`, so it runs before the router's own handler and can
 * still cancel. Scoped to in-app hash links (`href` starting `#/`), which is what
 * the side navigation and breadcrumbs render under HashRouter — an external link
 * or a plain button is left alone.
 *
 * Two routes around the click are covered on request:
 * - `{ hashChange: true }` also asks when the hash changes without a click the hook
 *   saw (browser Back and Forward, a typed URL). Declining puts the URL the user was
 *   on back (`e.oldURL`, so its query survives) and tells the router, so the page
 *   stays. A change that follows a click the user already confirmed is not asked
 *   about twice.
 * - The returned `confirmLeave()` is for a programmatic `navigate()`, which changes
 *   no hash the browser reports: call it first and navigate only when it returns
 *   true. It returns true without asking when nothing is unsaved.
 */

import { useCallback, useEffect, useRef } from 'react';

export interface UnsavedChangesGuardOptions {
  /** Also ask when the hash changes without a guarded click (browser Back and Forward). */
  hashChange?: boolean;
}

export const useUnsavedChangesGuard = (
  hasUnsavedChanges: boolean,
  message: string,
  { hashChange = false }: UnsavedChangesGuardOptions = {},
): (() => boolean) => {
  // Read at the click, so a new message (in another language) does not subscribe the
  // listeners again.
  const messageRef = useRef(message);
  messageRef.current = message;
  const unsavedRef = useRef(hasUnsavedChanges);
  unsavedRef.current = hasUnsavedChanges;
  // The href of the click the user last confirmed, so the hash change it causes is not
  // asked about again. Matched on the new hash rather than kept as a flag, so a click the
  // router handled without a hash change cannot let a later Back through unasked.
  const confirmedHrefRef = useRef<string | null>(null);

  useEffect(() => {
    if (!hasUnsavedChanges) return undefined;

    // Tab close / reload. The browser shows its own wording; the message is only
    // used for the in-app case below.
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      // Assigning returnValue is what actually triggers the prompt in some
      // browsers; preventDefault alone is not universally honoured.
      event.returnValue = '';
    };

    const onClickCapture = (event: MouseEvent) => {
      // Only a plain left click can be a navigation we are able to cancel;
      // modifier-clicks open a new tab and leave this page (and its edits) intact.
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
        return;
      }
      const anchor = (event.target as HTMLElement | null)?.closest?.('a');
      const href = anchor?.getAttribute('href');
      if (!href || !href.startsWith('#/')) return;

      // Navigating to where we already are discards nothing.
      if (href.slice(1) === window.location.hash.slice(1)) return;

      if (window.confirm(messageRef.current)) {
        confirmedHrefRef.current = href;
      } else {
        event.preventDefault();
        event.stopPropagation();
      }
    };

    const onHashChange = (event: HashChangeEvent) => {
      const confirmed = confirmedHrefRef.current;
      confirmedHrefRef.current = null;
      if (confirmed !== null && new URL(event.newURL).hash === confirmed) return;
      if (window.confirm(messageRef.current)) return;
      // pushState fires no hashchange, so this does not loop. The router has already
      // read the new location from the popstate before this event; a popstate of
      // its own makes it read the restored one, so the page does not change.
      window.history.pushState(null, '', event.oldURL);
      window.dispatchEvent(new PopStateEvent('popstate'));
    };

    window.addEventListener('beforeunload', onBeforeUnload);
    document.addEventListener('click', onClickCapture, true);
    if (hashChange) window.addEventListener('hashchange', onHashChange);
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload);
      document.removeEventListener('click', onClickCapture, true);
      if (hashChange) window.removeEventListener('hashchange', onHashChange);
      confirmedHrefRef.current = null;
    };
  }, [hasUnsavedChanges, hashChange]);

  return useCallback(() => !unsavedRef.current || window.confirm(messageRef.current), []);
};

export default useUnsavedChangesGuard;
