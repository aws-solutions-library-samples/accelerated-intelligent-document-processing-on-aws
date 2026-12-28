// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The unsaved-changes guard under a real HashRouter, for every way off the screen.
 *
 * What has to hold: with unsaved edits, each navigation away asks, however many times
 * the user has already said no, and saying no leaves the screen, its URL and the
 * router where they were. That covers a side-navigation link, a router `<Link>`, and
 * browser Back and Forward, which are not clicks: a user who declined the link prompt
 * and then pressed Back used to leave with no question and lose the edits. Saying
 * yes leaves, and a move that only changes the query keeps the screen and does not ask.
 */

import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { HashRouter, Link, Route, Routes, useLocation, useNavigate } from 'react-router';
import SideNavigation from '@cloudscape-design/components/side-navigation';
import { afterEach, beforeEach, describe, expect, it, type MockInstance, vi } from 'vitest';

import useUnsavedChangesGuard from '../use-unsaved-changes-guard';

const EditScreen = ({ dirty: initiallyDirty }: { dirty: boolean }) => {
  const [dirty, setDirty] = React.useState(initiallyDirty);
  useUnsavedChangesGuard(dirty, 'discard?');
  const navigate = useNavigate();
  return (
    <div data-testid="edit-screen">
      <button onClick={() => setDirty(true)}>edit a field</button>
      <button onClick={() => navigate('/edit?field=Name')}>focus field</button>
    </div>
  );
};

const Where = () => {
  const location = useLocation();
  return <div data-testid="where">{location.pathname + location.search}</div>;
};

const renderApp = (dirty = true) =>
  render(
    <HashRouter>
      <SideNavigation items={[{ type: 'link', text: 'Documents', href: '#/documents' }]} />
      <Link to="/test-studio">Test Studio</Link>
      <Link to="/edit">Open editor</Link>
      <Where />
      <Routes>
        <Route path="/list" element={<div>list</div>} />
        <Route path="/edit" element={<EditScreen dirty={dirty} />} />
        <Route path="*" element={<div>elsewhere</div>} />
      </Routes>
    </HashRouter>,
  );

type Via = 'hash link' | 'router link';
const VIAS: Via[] = ['hash link', 'router link'];

const where = () => screen.getByTestId('where').textContent;
const editScreenShown = () => screen.queryByTestId('edit-screen') !== null;

/*
 * jsdom moves through history on timers and fires `popstate` from them, so every wait
 * below is on that event rather than on the clock. The listener is registered before
 * anything is rendered, in the capture phase on `window`, so it runs ahead of the
 * guard's own capture listener and sees each `popstate` even when the guard stops it
 * from reaching the router.
 */
let popStateWaiters: Array<() => void> = [];
const onPopStateSeen = () => {
  const waiters = popStateWaiters;
  popStateWaiters = [];
  waiters.forEach((resolve) => resolve());
};
/**
 * Resolves after the next `popstate` has been dispatched to every listener: the
 * promise continuation is a microtask, which runs once the timer task dispatching
 * the event has returned.
 *
 * It rejects if no `popstate` arrives within a bound far above any passing run, so a
 * hook that stops producing the event fails here, naming what was awaited, instead
 * of hanging to the test timeout with its act() still open for the next test.
 */
const POPSTATE_BOUND_MS = 5000;
const nextPopState = (awaited: string) =>
  new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      popStateWaiters = popStateWaiters.filter((waiter) => waiter !== settle);
      reject(new Error(`no popstate within ${POPSTATE_BOUND_MS} ms for ${awaited}`));
    }, POPSTATE_BOUND_MS);
    const settle = () => {
      clearTimeout(timer);
      resolve();
    };
    popStateWaiters.push(settle);
  });

let historyGo: MockInstance<History['go']>;

/**
 * Browser Back (or Forward), waited for event by event: the move's own `popstate`,
 * then, when the guard answered it by stepping the browser back with
 * `history.go()`, the `popstate` of that step as well. On return the router has
 * rendered whatever it heard, and nothing the move set off is still pending.
 */
const traverse = async (delta: number) => {
  await act(async () => {
    const goCallsBefore = historyGo.mock.calls.length;
    const moved = nextPopState(`history.go(${delta})`);
    window.history.go(delta);
    await moved;
    const guardSteps = historyGo.mock.calls.length - goCallsBefore - 1;
    // The guard answers a declined move with at most one step back; a second would
    // move a real browser twice, though jsdom resolves both to the same entry.
    expect(guardSteps).toBeLessThanOrEqual(1);
    if (guardSteps === 1) await nextPopState("the guard's step back");
  });
};

describe('useUnsavedChangesGuard under HashRouter', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '#/list');
    popStateWaiters = [];
    window.addEventListener('popstate', onPopStateSeen, true);
    historyGo = vi.spyOn(window.history, 'go');
  });

  afterEach(() => {
    window.removeEventListener('popstate', onPopStateSeen, true);
    vi.restoreAllMocks();
  });

  /**
   * Opens the list, then the edit screen, so Back has somewhere to go: through a plain
   * hash change, which makes a history entry the router did not write (as a
   * side-navigation item does), or through a router `<Link>`, whose entry carries the
   * router's index.
   */
  const openEditScreen = async (dirty = true, via: Via = 'hash link') => {
    const view = renderApp(dirty);
    if (via === 'router link') {
      // The router pushes the entry and renders synchronously, inside the click's act().
      fireEvent.click(screen.getByText('Open editor'));
    } else {
      // A fragment navigation fires `popstate` from a jsdom timer; the router renders
      // from that event.
      await act(async () => {
        const moved = nextPopState('the hash change to #/edit');
        window.location.hash = '#/edit';
        await moved;
      });
    }
    expect(editScreenShown()).toBe(true);
    expect(where()).toBe('/edit');
    return view;
  };

  it.each(VIAS)('asks on every link click and every Back, however many times the user stays (opened by %s)', async (via) => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(true, via);

    fireEvent.click(screen.getByText('Documents'));
    fireEvent.click(screen.getByText('Test Studio'));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(where()).toBe('/edit');

    await traverse(-1);
    expect(confirm).toHaveBeenCalledTimes(3);
    expect(window.location.hash).toBe('#/edit');
    expect(where()).toBe('/edit');
    expect(editScreenShown()).toBe(true);

    await traverse(-1);
    expect(confirm).toHaveBeenCalledTimes(4);
    expect(window.location.hash).toBe('#/edit');
    expect(editScreenShown()).toBe(true);

    fireEvent.click(screen.getByText('Documents'));
    expect(confirm).toHaveBeenCalledTimes(5);
    expect(editScreenShown()).toBe(true);
  });

  it('asks on Forward too, every time, and stays when the user says no', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(false, 'router link');
    // An entry ahead of the edit screen to go Forward to, left with nothing unsaved.
    fireEvent.click(screen.getByText('Test Studio'));
    expect(where()).toBe('/test-studio');
    await traverse(-1);
    expect(editScreenShown()).toBe(true);
    expect(confirm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('edit a field'));

    await traverse(1);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(window.location.hash).toBe('#/edit');
    expect(editScreenShown()).toBe(true);
    await traverse(1);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(window.location.hash).toBe('#/edit');
    expect(where()).toBe('/edit');
  });

  it.each(VIAS)('keeps asking on Back after each refusal and leaves when the user agrees (opened by %s)', async (via) => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(true, via);

    await traverse(-1);
    expect(confirm).toHaveBeenCalledTimes(1);
    await traverse(-1);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(editScreenShown()).toBe(true);

    confirm.mockReturnValue(true);
    await traverse(-1);
    expect(where()).toBe('/list');
    expect(confirm).toHaveBeenCalledTimes(3);
    expect(editScreenShown()).toBe(false);
  });

  it('does not ask when Back only changes the query, which keeps the screen and its edits', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen();
    fireEvent.click(screen.getByText('focus field'));
    expect(where()).toBe('/edit?field=Name');

    await traverse(-1);
    expect(where()).toBe('/edit');

    expect(confirm).not.toHaveBeenCalled();
    // The move was processed and the guard did not step the browser anywhere: the
    // only history.go() is the test's own Back.
    expect(historyGo).toHaveBeenCalledTimes(1);
    // The discriminator: the next Back does leave the screen, and is asked about.
    await traverse(-1);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(editScreenShown()).toBe(true);
  });

  it('does not ask on Back with nothing unsaved', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(false);

    await traverse(-1);
    expect(where()).toBe('/list');

    expect(confirm).not.toHaveBeenCalled();
    expect(historyGo).toHaveBeenCalledTimes(1);
    expect(window.location.hash).toBe('#/list');
  });
});
