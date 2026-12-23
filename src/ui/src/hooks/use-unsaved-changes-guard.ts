// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Confirm before navigation discards unsaved edits, every time it would, until the
 * edits are saved or discarded.
 *
 * Three ways off the page are guarded:
 *
 * - **Tab close and reload**, through `beforeunload`. The browser shows its own
 *   wording.
 * - **An in-app link**, by intercepting the click. React Router's `useBlocker` would
 *   be the right tool and is not available here: it requires a data router
 *   (`createHashRouter` / `createBrowserRouter`), and the app mounts a plain
 *   `<HashRouter>`. The listener is in the capture phase on `document`, so it runs
 *   before the router's own handler and can still cancel. It is scoped to in-app hash
 *   links (`href` starting `#/`), which is what the side navigation, breadcrumbs and
 *   `<Link>` render under HashRouter; an external link or a plain button is left alone.
 * - **Browser Back and Forward**, which are not clicks at all: the URL has already
 *   moved when `popstate` fires, and the router's own `popstate` listener renders the
 *   new route. So the guard listens in the capture phase on `window`, which runs
 *   before the router's listener, and when the user stays it stops the event from
 *   reaching the router and steps the browser back to the entry it came from. The
 *   router never hears about either move, so its idea of where it is stays right.
 *   Without this, a user who declined the link prompt and then pressed Back left
 *   the screen with no question and lost the edits.
 *
 * Nothing here is consumed by a prompt. Every listener stays subscribed while there
 * are unsaved changes, and the only state carried between events is the one step
 * the guard itself is undoing, which is cleared by the event that step produces.
 *
 * A `navigate()` call from code (a Cloudscape `Link` with `onFollow` and no `href`,
 * for instance) is not a click on an anchor and is not seen here. The returned
 * `confirmLeave()` is for such a call: call it first and navigate only when it
 * returns true. It returns true without asking when nothing is unsaved.
 */

import { useCallback, useContext, useEffect, useRef } from 'react';
import { UNSAFE_LocationContext } from 'react-router';

/**
 * Where the current history entry sits, by two independent counts.
 *
 * `nav` is the Navigation API's index, which every entry has, however it was made;
 * where the browser has the API (Chromium-based browsers, recent Safari and Firefox)
 * it is the one used. `router` is the index React Router (v6 and v7 alike) keeps in
 * `history.state`, which only the entries the router pushed carry: a plain hash link,
 * such as a side-navigation item, makes an entry without one.
 */
interface Position {
  nav: number | null;
  router: number | null;
}

const currentPosition = (): Position => {
  const nav = (window as { navigation?: { currentEntry?: { index?: unknown } | null } }).navigation?.currentEntry?.index;
  const idx = (window.history.state as { idx?: unknown } | null)?.idx;
  return { nav: typeof nav === 'number' && nav >= 0 ? nav : null, router: typeof idx === 'number' ? idx : null };
};

/** How many entries back (positive) or forward the browser just moved, when known. */
const stepsMoved = (from: Position, to: Position): number | null => {
  if (from.nav !== null && to.nav !== null) return from.nav - to.nav;
  if (from.router !== null && to.router !== null) return from.router - to.router;
  return null;
};

/** The route path of a HashRouter URL hash, without its query or fragment. */
const routePath = (hash: string): string => hash.replace(/^#/, '').split(/[?#]/)[0] || '/';

/** The history entry the user is on: what the guard returns to when they stay. */
interface Entry {
  position: Position;
  path: string;
  href: string;
  state: unknown;
}

const currentEntry = (): Entry => ({
  position: currentPosition(),
  path: routePath(window.location.hash),
  href: window.location.href,
  state: window.history.state,
});

export const useUnsavedChangesGuard = (hasUnsavedChanges: boolean, message: string): (() => boolean) => {
  // Read at the event, so a new message (in another language) does not subscribe the
  // listeners again.
  const messageRef = useRef(message);
  messageRef.current = message;
  const unsavedRef = useRef(hasUnsavedChanges);
  unsavedRef.current = hasUnsavedChanges;

  // Where the user is, as the router last rendered it. `popstate` fires after the URL
  // has moved, so the entry being left has to be known beforehand. Outside a router
  // (a unit test of the hook alone) the context is null and the window's state is
  // read when the listeners subscribe instead.
  const routerLocation = useContext(UNSAFE_LocationContext)?.location ?? null;
  const here = useRef<Entry | null>(null);
  useEffect(() => {
    if (routerLocation) here.current = currentEntry();
  }, [routerLocation?.key, routerLocation?.pathname, routerLocation?.search]);

  useEffect(() => {
    if (!hasUnsavedChanges) return undefined;
    if (!here.current) here.current = currentEntry();

    // Tab close / reload. The browser shows its own wording; the message is only
    // used for the in-app cases below.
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
      // A link that opens in another tab or window leaves this one intact.
      const target = anchor?.getAttribute('target');
      if (target && target !== '_self') return;

      // Navigating to where we already are discards nothing.
      if (href.slice(1) === window.location.hash.slice(1)) return;

      if (!window.confirm(messageRef.current)) {
        event.preventDefault();
        event.stopPropagation();
      }
    };

    // The step back to the entry the user declined to leave. Its own `popstate` is
    // the guard's, not the user's, so it is swallowed rather than asked about; the
    // flag is cleared by that event, so the next Back asks again.
    let restoring = false;
    const onPopStateCapture = (event: PopStateEvent) => {
      if (restoring) {
        restoring = false;
        event.stopImmediatePropagation();
        return;
      }
      const from = here.current;
      // A move within the same screen (only the query changed, such as `?field=`)
      // keeps this component and its edits.
      if (!from || routePath(window.location.hash) === from.path) return;
      if (window.confirm(messageRef.current)) return;

      event.stopImmediatePropagation();
      const steps = stepsMoved(from.position, currentPosition());
      if (steps) {
        restoring = true;
        window.history.go(steps);
      } else {
        // Neither count reaches the entry just moved to (a browser without the
        // Navigation API, and an entry the router did not write), so the distance
        // is unknown. Put the screen's own URL back as a new entry instead: the
        // router, which never heard of the move, is already showing it. Back asks
        // again from there; what is lost is the Forward history past this entry.
        window.history.pushState(from.state, '', from.href);
        here.current = currentEntry();
      }
    };

    window.addEventListener('beforeunload', onBeforeUnload);
    document.addEventListener('click', onClickCapture, true);
    window.addEventListener('popstate', onPopStateCapture, true);
    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload);
      document.removeEventListener('click', onClickCapture, true);
      window.removeEventListener('popstate', onPopStateCapture, true);
    };
  }, [hasUnsavedChanges]);

  return useCallback(() => !unsavedRef.current || window.confirm(messageRef.current), []);
};

export default useUnsavedChangesGuard;
