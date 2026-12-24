// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A production queue's page, for an Admin. What has to hold: Queue Progress is a bar of
 * the documents assigned or in progress, of all the queue's documents (a finished item
 * leaves its queue); Key Metrics shows exactly Pending, Assigned, In Progress,
 * Annotators (how many are listed) and Priority; the Annotators table lists each listed
 * Annotator, and anyone still holding documents, with the documents assigned to each;
 * the Documents table shows Document, Queue, Reason, State and Annotator, then the row
 * Actions menu, and offers Source, Priority and Age in its settings, kept in the browser
 * under the page's own key; the page reports the queue's name for the breadcrumb; and the Settings
 * dialog stays open, keeping what was typed, through a refresh that briefly returns no
 * definition, without carrying one queue's definition to another queue's page; and the
 * routing rules that send documents to the queue are listed, with what to do when there
 * are none and an error when they cannot be read.
 */

import React from 'react';
import { act, fireEvent, waitFor } from '@testing-library/react';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const defaultQueue = {
  id: 'default',
  name: 'Default',
  description: '',
  priority: 50,
  checklist: [],
  rejectReasons: [],
  releaseReasons: [],
  timeLimitMinutes: 60,
  eligibleAnnotators: ['a@example.com', 'b@example.com'],
  isDefaultQueue: true,
  enabled: true,
  version: 4,
};
const { listReviewQueues, getReviewQueueReferences, fetchQueueItems, role } = vi.hoisted(() => ({
  listReviewQueues: vi.fn(),
  getReviewQueueReferences: vi.fn(),
  fetchQueueItems: vi.fn(),
  role: { isAdmin: true },
}));

const firstPage = (nextToken: string | null = null) => ({
  items: [
    {
      objectKey: 'in/doc.pdf',
      cycleId: 'c1',
      profile: 'default',
      queue: 'default',
      priority: 50,
      state: 'OPEN',
      enqueuedAt: '2026-10-22T00:00:00.000Z',
      reasons: [],
      reasonCount: 0,
      isMine: false,
    },
  ],
  nextToken,
});

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
// The poll is driven by hand: `poll.tick()` runs the page's poll callback as one interval tick would.
const poll = vi.hoisted(() => ({ tick: async (): Promise<void> => undefined }));
vi.mock('../../../hooks/use-polling', async () => {
  const { useEffect } = await import('react');
  const usePolling = (callback: () => void | Promise<void>, { enabled, immediate }: { enabled: boolean; immediate?: boolean }) => {
    poll.tick = async () => {
      await callback();
    };
    useEffect(() => {
      if (enabled && immediate) void callback();
    }, [enabled]);
  };
  return { default: usePolling, usePolling };
});
vi.mock('../../../contexts/app', () => ({ default: () => ({ setSuccessMessage: vi.fn(), setErrorMessage: vi.fn() }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: role.isAdmin, isAnnotator: !role.isAdmin, loading: false }) }));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../reviewer-assignment', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../reviewer-assignment')>()),
  listReviewQueues: () => listReviewQueues(),
  getReviewQueueReferences: (queueId: string) => getReviewQueueReferences(queueId),
  listAnnotatorEmails: async () => [],
}));
vi.mock('../review-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../review-api')>()),
  fetchQueueItems: (args: unknown) => fetchQueueItems(args),
  fetchQueuesOverview: async () => ({
    queues: [
      {
        summary: { name: 'default', displayName: 'Default', depth: 5, unclaimed: 2, claimed: 3, inProgress: 1, annotators: 2 },
        reviewers: [
          { email: 'a@example.com', claimed: 2 },
          { email: 'gone@example.com', claimed: 1 },
        ],
      },
    ],
  }),
}));

// The bulk dialog has its own tests; here it only shows which mode the page opened it in.
vi.mock('../../review-bulk/BulkSkipModal', () => ({
  default: ({ mode }: { mode: string }) => <div data-testid="bulk-skip">{mode}</div>,
}));

import ReviewQueuePage from '../ReviewQueuePage';
import { queueAnnotatorRows } from '../QueueAnnotatorsTable';

let navigateTo: (path: string) => void = () => undefined;
const Navigator = () => {
  navigateTo = useNavigate();
  return null;
};

const renderPage = async (onName?: (name: string) => void, rows = 1) => {
  renderWithIntl(
    <MemoryRouter initialEntries={['/review-queues/queues/default']}>
      <Navigator />
      <Routes>
        <Route path="/review-queues/queues/:queue" element={<ReviewQueuePage onName={onName} />} />
      </Routes>
    </MemoryRouter>,
  );
  await waitFor(() => expect(createWrapper(document.body).findAllTables()).toHaveLength(3));
  await waitFor(() => expect(itemsTable().findRows()).toHaveLength(rows));
};

beforeEach(() => {
  listReviewQueues.mockReset().mockResolvedValue([defaultQueue]);
  getReviewQueueReferences.mockReset().mockResolvedValue([]);
  fetchQueueItems.mockReset().mockResolvedValue(firstPage());
  role.isAdmin = true;
  // The Documents table keeps its settings in the browser.
  localStorage.clear();
});

const tables = () => createWrapper(document.body).findAllTables();
// In page order: the Annotators, the routing rules that use the queue, the documents.
const annotatorsTable = () => tables()[0];
const referencesTable = () => tables()[1];
const itemsTable = () => tables()[2];
const headers = (t: ReturnType<typeof annotatorsTable>) => t.findColumnHeaders().map((h) => h.getElement().textContent);

describe('a production queue page', () => {
  it('shows the work underway in Queue Progress, before Key Metrics', async () => {
    await renderPage();
    const bar = createWrapper(document.body).findProgressBar()!;
    // claimed 3 (assigned or in progress) of unclaimed 2 + claimed 3.
    expect(bar.findAdditionalInfo()!.getElement().textContent).toBe('3 of 5 documents assigned or in progress');
    const titles = createWrapper(document.body)
      .findAllContainers()
      .map((c) => c.findHeader()?.getElement().textContent);
    expect(titles.indexOf('Queue Progress')).toBeLessThan(titles.indexOf('Key Metrics'));
  });

  it('shows Pending, Assigned, In Progress, Annotators and Priority in Key Metrics', async () => {
    await renderPage();
    const pairs = createWrapper(document.body).findKeyValuePairs()!;
    expect(pairs.findItems().map((i) => i.findLabel()?.getElement().textContent)).toEqual([
      'Pending',
      'Assigned',
      'In Progress',
      'Annotators',
      'Priority',
    ]);
    expect(pairs.findItems().map((i) => i.findValue()?.getElement().textContent)).toEqual(['2', '2', '1', '2', '50']);
  });

  it('lists each Annotator with the documents assigned to them', async () => {
    await renderPage();
    expect(headers(annotatorsTable())).toEqual(['Annotator', 'Assigned documents']);
    const rows = annotatorsTable()
      .findRows()
      .map((r) => r.getElement().textContent);
    expect(rows).toEqual(['a@example.com2', 'b@example.com0', 'gone@example.com (not listed)1']);
  });

  it('shows Document, Queue, Reason, State, Annotator and Actions in the Documents table', async () => {
    await renderPage();
    expect(itemsTable().findHeaderSlot()!.getElement().textContent).toContain('Documents');
    // After the selection column.
    expect(headers(itemsTable()).slice(1)).toEqual(['Document', 'Queue', 'Reason', 'State', 'Annotator', 'Actions']);
  });

  it('offers Source, Priority and Age in the settings of the Documents table, and keeps the choice under its own key', async () => {
    await renderPage();
    const preferences = itemsTable().findCollectionPreferences()!;
    act(() => preferences.findTriggerButton().click());
    const options = preferences.findModal()!.findContentDisplayPreference()!.findOptions();
    expect(options.map((o) => o.findLabel().getElement().textContent)).toEqual([
      'Document',
      'Source',
      'Queue',
      'Priority',
      'Age',
      'Reason',
      'State',
      'Annotator',
    ]);

    act(() => options[4].findVisibilityToggle().findNativeInput().click());
    act(() => preferences.findModal()!.findConfirmButton()!.click());

    expect(headers(itemsTable()).slice(1)).toEqual(['Document', 'Queue', 'Age', 'Reason', 'State', 'Annotator', 'Actions']);
    expect(JSON.parse(localStorage.getItem('review-queue-items-preferences')!).contentDisplay).toContainEqual({ id: 'age', visible: true });
  });

  it.each([
    ['cases', ['case'], 'Cases', 'Case'],
    ['documents and cases', ['document', 'case'], 'Documents and cases', 'Document or case'],
  ])('names the table and its first column for what the queue holds: %s', async (_what, kinds, title, column) => {
    const [doc] = firstPage().items;
    const items = kinds.map((kind) =>
      kind === 'case' ? { ...doc, objectKey: 'CASE#c-1#review', profile: '', subject: 'case', case: { title: 'Order number 1042' } } : doc,
    );
    fetchQueueItems.mockResolvedValue({ items, nextToken: null });
    await renderPage(undefined, items.length);
    expect(itemsTable().findHeaderSlot()!.findHeader()!.findHeadingText().getElement().textContent).toBe(title);
    expect(headers(itemsTable())[1]).toBe(column);
  });
});

describe('the routing rules that use the queue', () => {
  const referencesSection = () =>
    createWrapper(document.body)
      .findAllContainers()
      .find((c) => (c.findHeader()?.getElement().textContent ?? '').includes('Routing rules that use this queue'))!;

  it('are read once for this queue and listed by profile, revision, rule and whether Review Routing is on', async () => {
    getReviewQueueReferences.mockResolvedValue([
      { profile: 'lending', revision: 3, published: true, ruleId: 'big', ruleLabel: 'Big loans', reviewRoutingEnabled: true },
      { profile: 'lending', revision: 4, published: false, ruleId: 'big', ruleLabel: 'Big loans', reviewRoutingEnabled: true },
      { profile: 'mortgage', revision: null, published: true, ruleId: 'plain', ruleLabel: null, reviewRoutingEnabled: false },
      { profile: 'claims', revision: 2, published: true, ruleId: '', ruleLabel: null, reviewRoutingEnabled: true },
    ]);
    await renderPage();
    await waitFor(() => expect(referencesTable().findRows()).toHaveLength(4));

    expect(getReviewQueueReferences.mock.calls).toEqual([['default']]);
    expect(headers(referencesTable())).toEqual(['Configuration profile', 'Revision', 'Routing rule', 'Review Routing']);
    expect(
      referencesTable()
        .findRows()
        .map((row) => row.findAll('td, th').map((cell) => cell.getElement().textContent)),
    ).toEqual([
      ['lending', 'published r3', 'Big loans (big)', 'On'],
      ['lending', 'current', 'Big loans (big)', 'On'],
      ['mortgage', 'published', 'plain', 'Off: not evaluated'],
      ['claims', 'published r2', 'Default outcome', 'On'],
    ]);
    expect(referencesSection().findHeader()!.getElement().textContent).toContain('(4)');
    // Each profile opens on its Routing Rules tab.
    expect(referencesTable().findBodyCell(1, 1)!.findLink()!.getElement().getAttribute('href')).toBe(
      '#/documents/config/lending?tab=routing',
    );
  });

  it('say what to do when no routing rule names the queue', async () => {
    await renderPage();

    const empty = referencesTable().findEmptySlot()!;
    expect(empty.getElement().textContent).toContain('No routing rule sends documents to this queue.');
    expect(empty.getElement().textContent).toContain('add a routing rule on the Routing Rules tab of a configuration profile');
    // The tab is named as the configuration page names it.
    expect(referencesSection().findHeader()!.getElement().textContent).toContain('Change them on the Routing Rules tab of the profile.');
    expect(empty.findButton()!.getElement().getAttribute('href')).toBe('#/documents/config');
    expect(referencesSection().findHeader()!.getElement().textContent).toContain('(0)');
  });

  it('show an error when they cannot be read, and read them again on Retry', async () => {
    getReviewQueueReferences.mockRejectedValueOnce(new Error('boom'));
    window.location.hash = '';
    renderWithIntl(
      <MemoryRouter initialEntries={['/review-queues/queues/default']}>
        <Routes>
          <Route path="/review-queues/queues/:queue" element={<ReviewQueuePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(referencesSection().findContent().findAlert()).not.toBeNull());
    const alert = referencesSection().findContent().findAlert()!;
    expect(alert.findHeader()!.getElement().textContent).toBe("Couldn't load the routing rules that use this queue");
    expect(alert.findContent().getElement().textContent).toBe('Failed to read the routing rules that use this queue: boom');

    act(() => alert.findActionSlot()!.findButton()!.click());

    await waitFor(() => expect(referencesSection().findContent().findAlert()).toBeNull());
    expect(getReviewQueueReferences).toHaveBeenCalledTimes(2);
    expect(referencesSection().findContent().findTable()!.findEmptySlot()).not.toBeNull();
  });

  it('are not read or shown for an Annotator', async () => {
    role.isAdmin = false;
    renderWithIntl(
      <MemoryRouter initialEntries={['/review-queues/queues/default']}>
        <Routes>
          <Route path="/review-queues/queues/:queue" element={<ReviewQueuePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(tables()[0].findRows()).toHaveLength(1));

    expect(tables()).toHaveLength(1);
    expect(referencesSection()).toBeUndefined();
    expect(getReviewQueueReferences).not.toHaveBeenCalled();
  });

  it('are read again by the page Refresh, not by the poll', async () => {
    await renderPage();
    expect(getReviewQueueReferences).toHaveBeenCalledTimes(1);

    const refresh = createWrapper(document.body)
      .findAllButtons()
      .find((b) => b.getElement().getAttribute('aria-label') === 'Refresh')!;
    await act(async () => {
      refresh.click();
    });

    await waitFor(() => expect(getReviewQueueReferences).toHaveBeenCalledTimes(2));
  });
});

describe("the Documents table's actions", () => {
  it('shows Assign and Unassign as buttons and groups the rest under More actions', async () => {
    await renderPage();
    const slot = itemsTable().findHeaderSlot()!;
    expect(slot.findAllButtons().map((b) => b.getElement().textContent)).toEqual(expect.arrayContaining(['Assign to…', 'Unassign']));
    const menu = slot.findButtonDropdown()!;
    expect(menu.getElement().textContent).toContain('More actions');
    menu.openDropdown();
    expect(menu.getElement().textContent).toMatch(/Queue.*Skip reviews/s);
    expect(menu.findItems().map((i) => i.getElement().getAttribute('data-testid'))).toEqual([
      'move',
      'remove',
      'skip-selected',
      'skip-by-profile',
    ]);
  });

  it('opens Skip All Reviews by profile from the menu', async () => {
    await renderPage();
    const menu = itemsTable().findHeaderSlot()!.findButtonDropdown()!;
    menu.openDropdown();
    act(() => menu.findItemById('skip-by-profile')!.click());
    await waitFor(() => expect(document.querySelector('[data-testid="bulk-skip"]')?.textContent).toBe('PROFILE'));
  });
});

describe('the Annotator column', () => {
  it("can be sorted, so each person's documents read together", async () => {
    await renderPage();
    const at = headers(itemsTable()).indexOf('Annotator');
    expect(at).toBeGreaterThan(-1);
    // Cloudscape renders a sorting control only on a column with a sortingField.
    expect(itemsTable().findColumnSortingArea(at + 1)).not.toBeNull();
  });
});

describe('the queue name', () => {
  it('is reported for the breadcrumb', async () => {
    const onName = vi.fn();
    await renderPage(onName);
    expect(onName).toHaveBeenCalledWith('Default');
  });
});

describe('queueAnnotatorRows', () => {
  it('puts the listed Annotators first, then anyone else holding items', () => {
    expect(
      queueAnnotatorRows(
        ['B@x.com', 'a@x.com'],
        [
          { email: 'c@x.com', claimed: 4 },
          { email: 'b@x.com', claimed: 1 },
        ],
      ),
    ).toEqual([
      { email: 'b@x.com', assigned: 1, listed: true },
      { email: 'a@x.com', assigned: 0, listed: true },
      { email: 'c@x.com', assigned: 4, listed: false },
    ]);
  });
});

describe('the queue Settings dialog', () => {
  const settingsModal = () =>
    createWrapper(document.body)
      .findAllModals()
      .find((m) => m.findHeader().getElement().textContent?.includes('Default'));
  const description = () => settingsModal()!.findContent().findTextarea()!;
  const refresh = async () => {
    const button = createWrapper(document.body)
      .findAllButtons()
      .find((b) => b.getElement().getAttribute('aria-label') === 'Refresh')!;
    await act(async () => {
      fireEvent.click(button.getElement());
    });
  };

  const openSettings = async () => {
    const settings = createWrapper(document.body)
      .findAllButtons()
      .find((b) => b.getElement().textContent === 'Settings')!;
    fireEvent.click(settings.getElement());
    await waitFor(() => expect(settingsModal()?.isVisible()).toBe(true));
  };

  it("does not carry one queue's definition over to another queue's page", async () => {
    await renderPage();
    await openSettings();
    await act(async () => {
      navigateTo('/review-queues/queues/claims');
    });
    // The listing has no 'claims', and the Default definition it held is not claims'.
    await waitFor(() => expect(settingsModal()?.isVisible() ?? false).toBe(false));
  });

  it('stays open, keeping what was typed, when a refresh briefly returns no definition', async () => {
    await renderPage();
    await openSettings();
    description().setTextareaValue('typed, not saved');

    listReviewQueues.mockResolvedValueOnce([]);
    await refresh();
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalledTimes(2));
    expect(settingsModal()?.isVisible()).toBe(true);
    expect(description().getTextareaValue()).toBe('typed, not saved');

    // The definition comes back: still the same dialog, still what was typed.
    await refresh();
    await waitFor(() => expect(listReviewQueues).toHaveBeenCalledTimes(3));
    expect(settingsModal()?.isVisible()).toBe(true);
    expect(description().getTextareaValue()).toBe('typed, not saved');
  });
});

describe('Load more', () => {
  const secondPage = {
    items: [{ ...firstPage().items[0], objectKey: 'in/second.pdf', cycleId: 'c2' }],
    nextToken: null,
  };
  const pageFor = (args: unknown) => Promise.resolve((args as { nextToken?: string }).nextToken === 'pt1' ? secondPage : firstPage('pt1'));

  const loadTwoPages = async () => {
    fetchQueueItems.mockImplementation(pageFor);
    await renderPage();
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });
    await waitFor(() => expect(itemsTable().findRows()).toHaveLength(2));
  };
  const refreshButton = () =>
    createWrapper(document.body)
      .findAllButtons()
      .find((b) => b.getElement().getAttribute('aria-label') === 'Refresh')!;

  it('is not undone by the poll, which reads the first page only and keeps the selection', async () => {
    await loadTwoPages();
    await act(async () => {
      itemsTable().findRowSelectionArea(2)!.click();
    });
    const callsBefore = fetchQueueItems.mock.calls.length;

    await act(async () => {
      await poll.tick();
    });

    // One read, of the first page; the page Load more added is kept as shown.
    expect(fetchQueueItems.mock.calls.length).toBe(callsBefore + 1);
    expect(fetchQueueItems).toHaveBeenLastCalledWith(expect.not.objectContaining({ nextToken: expect.anything() }));
    expect(itemsTable().findRows()).toHaveLength(2);
    expect(itemsTable().findRowSelectionArea(2)!.find('input')!.getElement()).toHaveProperty('checked', true);
  });

  it('keeps an item a poll pushed off a full first page', async () => {
    const item = (key: string, at: string) => ({ ...firstPage().items[0], objectKey: key, cycleId: key, enqueuedAt: at });
    const full = Array.from({ length: 100 }, (_, n) =>
      item(`in/a${String(n).padStart(3, '0')}.pdf`, `2026-10-22T00:${String(n % 60).padStart(2, '0')}:00.000Z`),
    );
    fetchQueueItems.mockImplementation((args: unknown) =>
      Promise.resolve(
        (args as { nextToken?: string }).nextToken === 'pt1' ? { items: [], nextToken: null } : { items: full, nextToken: 'pt1' },
      ),
    );
    await renderPage(undefined, 25);
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });
    const pages = () => itemsTable().findPagination()!.findPageNumbers().length;
    expect(pages()).toBe(4);

    // An older item arrives at the front, so the last of the first page moves to page 2.
    fetchQueueItems.mockResolvedValue({
      items: [item('in/moved.pdf', '2026-10-21T00:00:00.000Z'), ...full.slice(0, 99)],
      nextToken: 'pt1',
    });
    await act(async () => {
      await poll.tick();
    });

    // 101 items: the one pushed off the first page is still listed.
    expect(pages()).toBe(5);
  });

  it('drops an item that left a full first page and would still sort within it', async () => {
    const at = (n: number) => `2026-10-22T${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}:00.000Z`;
    const item = (n: number) => ({
      ...firstPage().items[0],
      objectKey: `in/s${String(n).padStart(3, '0')}.pdf`,
      cycleId: `s${n}`,
      enqueuedAt: at(n),
    });
    const full = Array.from({ length: 100 }, (_, n) => item(n));
    fetchQueueItems.mockImplementation((args: unknown) =>
      Promise.resolve(
        (args as { nextToken?: string }).nextToken === 'pt1' ? { items: [], nextToken: null } : { items: full, nextToken: 'pt1' },
      ),
    );
    await renderPage(undefined, 25);
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });
    const pages = () => itemsTable().findPagination()!.findPageNumbers().length;
    expect(pages()).toBe(4);

    // s000 is finished (it leaves the queue); s100 moves up into the first page.
    fetchQueueItems.mockResolvedValue({ items: [...full.slice(1), item(100)], nextToken: 'pt1' });
    await act(async () => {
      await poll.tick();
    });

    // 100 items, not 101: s000 sorted within the first page, so it is gone, not pushed off.
    expect(pages()).toBe(4);
    expect(document.body.textContent).not.toContain('s000.pdf');
  });

  it('keeps an item a poll pushed off a short first page that has a next page', async () => {
    // A scoped caller's page can be short and still have a token: the server skipped items it may not see.
    const at = (n: number) => `2026-10-22T00:00:${String(n).padStart(2, '0')}.000Z`;
    const item = (n: number) => ({ ...firstPage().items[0], objectKey: `in/k${n}.pdf`, cycleId: `k${n}`, enqueuedAt: at(n) });
    fetchQueueItems.mockImplementation((args: unknown) =>
      Promise.resolve(
        (args as { nextToken?: string }).nextToken === 'pt1'
          ? { items: [item(20)], nextToken: null }
          : { items: [item(1), item(2)], nextToken: 'pt1' },
      ),
    );
    await renderPage(undefined, 2);
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });
    await waitFor(() => expect(itemsTable().findRows()).toHaveLength(3));

    // An older item arrives; the short first page now ends before k2.
    fetchQueueItems.mockResolvedValue({ items: [item(0), item(1)], nextToken: 'pt1' });
    await act(async () => {
      await poll.tick();
    });

    expect(itemsTable().findRows()).toHaveLength(4);
    expect(document.body.textContent).toContain('k2.pdf');
  });

  it('shows only the first page when a poll finds no next page', async () => {
    await loadTwoPages();
    // The queue shrank to one page: the server returns no token.
    fetchQueueItems.mockResolvedValue(firstPage(null));
    await act(async () => {
      await poll.tick();
    });

    expect(itemsTable().findRows()).toHaveLength(1);
    expect(Array.from(document.querySelectorAll('button')).some((b) => b.textContent === 'Load more')).toBe(false);
  });

  it('keeps the rows shown when a poll gets an empty first page with a token', async () => {
    await loadTwoPages();
    // Every item the server read was outside the caller's scope: nothing to show, but a next page.
    fetchQueueItems.mockResolvedValue({ items: [], nextToken: 'pt1' });
    await act(async () => {
      await poll.tick();
    });

    expect(itemsTable().findRows()).toHaveLength(2);
  });

  it('offers Load more again after a Refresh found fewer pages and the queue grew back', async () => {
    await loadTwoPages();
    // The queue shrinks to one page, and the user refreshes.
    fetchQueueItems.mockImplementation(() => Promise.resolve(firstPage(null)));
    await act(async () => {
      fireEvent.click(refreshButton().getElement());
    });
    await waitFor(() => expect(itemsTable().findRows()).toHaveLength(1));

    // Documents arrive: the first page has a next page again.
    fetchQueueItems.mockImplementation(pageFor);
    await act(async () => {
      await poll.tick();
    });

    expect(Array.from(document.querySelectorAll('button')).some((b) => b.textContent === 'Load more')).toBe(true);
  });

  it('does not start Load more while a Refresh is still reading', async () => {
    fetchQueueItems.mockImplementation(pageFor);
    await renderPage();
    let answer: (value: unknown) => void = () => undefined;
    fetchQueueItems.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    await act(async () => {
      fireEvent.click(refreshButton().getElement());
    });
    const callsBefore = fetchQueueItems.mock.calls.length;

    // The button is off while the Refresh reads, and a click reads nothing.
    const button = await findButton('Load more');
    expect(button.hasAttribute('disabled') || button.getAttribute('aria-disabled') === 'true').toBe(true);
    await act(async () => {
      fireEvent.click(button);
    });
    expect(fetchQueueItems.mock.calls.length).toBe(callsBefore);

    await act(async () => {
      answer(firstPage('pt1'));
    });
    await waitFor(() =>
      expect(
        (Array.from(document.querySelectorAll('button')).find((b) => b.textContent === 'Load more') as HTMLButtonElement).disabled,
      ).toBe(false),
    );
  });

  it('lets Load more run while a poll is reading, and keeps its page', async () => {
    fetchQueueItems.mockImplementation(pageFor);
    await renderPage();
    let answer: (value: unknown) => void = () => undefined;
    fetchQueueItems.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    let tick: Promise<void> = Promise.resolve();
    await act(async () => {
      tick = poll.tick();
    });

    // The poll is still reading; Load more is on and reads its page.
    const button = await findButton('Load more');
    expect((button as HTMLButtonElement).disabled).toBe(false);
    await act(async () => {
      fireEvent.click(button);
    });
    await waitFor(() => expect(itemsTable().findRows()).toHaveLength(2));

    // The poll's late answer is superseded and does not take the page away.
    await act(async () => {
      answer(firstPage('pt1'));
      await tick;
    });
    expect(itemsTable().findRows()).toHaveLength(2);
  });

  it('skips a poll tick while Load more is still reading', async () => {
    fetchQueueItems.mockImplementation(pageFor);
    await renderPage();
    let answer: (value: unknown) => void = () => undefined;
    fetchQueueItems.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });
    const callsBefore = fetchQueueItems.mock.calls.length;

    await act(async () => {
      await poll.tick();
    });
    expect(fetchQueueItems.mock.calls.length).toBe(callsBefore);

    await act(async () => {
      answer(secondPage);
    });
    await waitFor(() => expect(itemsTable().findRows()).toHaveLength(2));
  });

  it('skips a poll tick while a read is still running', async () => {
    await loadTwoPages();
    let answer: (value: unknown) => void = () => undefined;
    fetchQueueItems.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    const callsBefore = fetchQueueItems.mock.calls.length;

    let first: Promise<void> = Promise.resolve();
    await act(async () => {
      first = poll.tick();
      await poll.tick();
    });
    expect(fetchQueueItems.mock.calls.length).toBe(callsBefore + 1);
    await act(async () => {
      answer(firstPage('pt1'));
      await first;
    });
    expect(itemsTable().findRows()).toHaveLength(2);
  });

  it('offers to load from the start when a later page is refused on a refresh', async () => {
    await loadTwoPages();
    fetchQueueItems.mockImplementation((args: unknown) =>
      (args as { nextToken?: string }).nextToken === 'pt1'
        ? Promise.reject({ errors: [{ message: 'BAD_CURSOR: nextToken is not valid', errorType: 'BadRequest' }] })
        : Promise.resolve(firstPage('pt1')),
    );

    await act(async () => {
      fireEvent.click(refreshButton().getElement());
    });

    await waitFor(() => expect(document.body.textContent).toContain('The rest of this list can no longer be loaded'));
    expect(itemsTable().findRows()).toHaveLength(1);
  });

  it('is not undone by a refresh, which reads every page shown again and keeps the selection', async () => {
    fetchQueueItems.mockImplementation(pageFor);
    await renderPage();
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });
    await waitFor(() => expect(itemsTable().findRows()).toHaveLength(2));
    // Select the item Load more added.
    await act(async () => {
      itemsTable().findRowSelectionArea(2)!.click();
    });

    const refresh = createWrapper(document.body)
      .findAllButtons()
      .find((b) => b.getElement().getAttribute('aria-label') === 'Refresh')!;
    const callsBefore = fetchQueueItems.mock.calls.length;
    await act(async () => {
      fireEvent.click(refresh.getElement());
    });
    await waitFor(() => expect(fetchQueueItems.mock.calls.length).toBe(callsBefore + 2));

    expect(itemsTable().findRows()).toHaveLength(2);
    expect(itemsTable().findRowSelectionArea(2)!.find('input')!.getElement()).toHaveProperty('checked', true);
  });
});

describe('a refused page token', () => {
  it('keeps the loaded items and offers to load the list from the start', async () => {
    fetchQueueItems.mockResolvedValue(firstPage('pt1.token-of-the-first-page'));
    await renderPage();

    fetchQueueItems.mockRejectedValueOnce({ errors: [{ message: 'BAD_CURSOR: nextToken is not valid', errorType: 'BadRequest' }] });
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });

    await waitFor(() => expect(document.body.textContent).toContain('The rest of this list can no longer be loaded'));
    expect(itemsTable().findRows()).toHaveLength(1);
    expect(fetchQueueItems).toHaveBeenLastCalledWith(expect.objectContaining({ nextToken: 'pt1.token-of-the-first-page' }));

    fetchQueueItems.mockResolvedValue(firstPage());
    await act(async () => {
      fireEvent.click(await findButton('Load from the start'));
    });

    await waitFor(() => expect(document.body.textContent).not.toContain('The rest of this list can no longer be loaded'));
    expect(fetchQueueItems).toHaveBeenLastCalledWith(expect.not.objectContaining({ nextToken: expect.anything() }));
    expect(itemsTable().findRows()).toHaveLength(1);
  });
});

const findButton = async (name: string): Promise<HTMLElement> => {
  let found: HTMLElement | undefined;
  await waitFor(() => {
    found = Array.from(document.querySelectorAll('button')).find((b) => b.textContent === name);
    expect(found).toBeTruthy();
  });
  return found as HTMLElement;
};
