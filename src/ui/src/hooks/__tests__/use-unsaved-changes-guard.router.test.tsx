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
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { HashRouter, Link, Route, Routes, useLocation, useNavigate } from 'react-router';
import SideNavigation from '@cloudscape-design/components/side-navigation';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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

/** Browser Back (or Forward), waited for: jsdom traverses history asynchronously. */
const traverse = async (delta: number, settled: () => void) => {
  await act(async () => {
    window.history.go(delta);
  });
  await waitFor(settled);
  // Let any step the guard takes to restore the entry land too.
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
};

describe('useUnsavedChangesGuard under HashRouter', () => {
  beforeEach(() => {
    window.history.replaceState(null, '', '#/list');
  });

  afterEach(() => {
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
    act(() => {
      if (via === 'router link') fireEvent.click(screen.getByText('Open editor'));
      else window.location.hash = '#/edit';
    });
    await waitFor(() => expect(editScreenShown()).toBe(true));
    return view;
  };

  it.each(VIAS)('asks on every link click and every Back, however many times the user stays (opened by %s)', async (via) => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(true, via);

    fireEvent.click(screen.getByText('Documents'));
    fireEvent.click(screen.getByText('Test Studio'));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(where()).toBe('/edit');

    await traverse(-1, () => expect(confirm).toHaveBeenCalledTimes(3));
    expect(window.location.hash).toBe('#/edit');
    expect(where()).toBe('/edit');
    expect(editScreenShown()).toBe(true);

    await traverse(-1, () => expect(confirm).toHaveBeenCalledTimes(4));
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
    await waitFor(() => expect(where()).toBe('/test-studio'));
    await traverse(-1, () => expect(editScreenShown()).toBe(true));
    expect(confirm).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('edit a field'));

    await traverse(1, () => expect(confirm).toHaveBeenCalledTimes(1));
    expect(window.location.hash).toBe('#/edit');
    expect(editScreenShown()).toBe(true);
    await traverse(1, () => expect(confirm).toHaveBeenCalledTimes(2));
    expect(window.location.hash).toBe('#/edit');
    expect(where()).toBe('/edit');
  });

  it.each(VIAS)('keeps asking on Back after each refusal and leaves when the user agrees (opened by %s)', async (via) => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(true, via);

    await traverse(-1, () => expect(confirm).toHaveBeenCalledTimes(1));
    await traverse(-1, () => expect(confirm).toHaveBeenCalledTimes(2));
    expect(editScreenShown()).toBe(true);

    confirm.mockReturnValue(true);
    await traverse(-1, () => expect(where()).toBe('/list'));
    expect(confirm).toHaveBeenCalledTimes(3);
    expect(editScreenShown()).toBe(false);
  });

  it('does not ask when Back only changes the query, which keeps the screen and its edits', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen();
    fireEvent.click(screen.getByText('focus field'));
    await waitFor(() => expect(where()).toBe('/edit?field=Name'));

    await traverse(-1, () => expect(where()).toBe('/edit'));

    expect(confirm).not.toHaveBeenCalled();
    // The discriminator: the next Back does leave the screen, and is asked about.
    await traverse(-1, () => expect(confirm).toHaveBeenCalledTimes(1));
    expect(editScreenShown()).toBe(true);
  });

  it('does not ask on Back with nothing unsaved', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await openEditScreen(false);

    await traverse(-1, () => expect(where()).toBe('/list'));

    expect(confirm).not.toHaveBeenCalled();
  });
});
