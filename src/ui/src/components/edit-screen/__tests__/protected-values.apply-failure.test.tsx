// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * When turning edits made to real values back into tokens fails for a reason a retry
 * can fix (a throttled or failed call), the view stays open with the reviewer's edits
 * in it, nothing is written to the working copy, and Apply edits can be pressed again.
 */
import { act, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: ['Reviewer', 'PiiRevealer'] }) }));

import { useProtectedValues } from '../protected-values';

const tokenized = { inference_result: { name: '[PII_NAME_0001]' } };
const revealed = { inference_result: { name: 'Jane Smith' } };
const edited = { inference_result: { name: 'Janet Smith' } };

describe('a failed Apply edits', () => {
  it('keeps the edits on screen and saves nothing', async () => {
    const setData = vi.fn();
    const view: { current: ReturnType<typeof useProtectedValues> | null } = { current: null };
    const Probe = () => {
      view.current = useProtectedValues({ objectKey: 'doc.pdf', sectionId: '1', data: tokenized, setData, pageIds: [], readOnly: false });
      return (
        <div>
          {view.current.controls}
          {view.current.notice}
        </div>
      );
    };
    graphql.mockResolvedValueOnce({ data: { revealProtectedValues: JSON.stringify({ status: 'ok', content: revealed, pageImages: {} }) } });
    renderWithIntl(<Probe />);
    await act(async () => {
      screen.getByRole('checkbox').click();
    });
    expect(view.current!.shown).toBe(true);

    act(() => view.current!.setData(edited));
    graphql.mockRejectedValueOnce(new Error('ThrottlingException'));
    let result: unknown = 'unset';
    await act(async () => {
      result = await view.current!.applyPending();
    });

    expect(result).toBeNull();
    expect(setData).not.toHaveBeenCalled();
    expect(view.current!.shown).toBe(true);
    expect(view.current!.data).toEqual(edited);
    expect(view.current!.pendingEdits).toBe(true);
    expect(screen.getByText('Your edits could not be turned into tokens')).toBeTruthy();

    graphql.mockResolvedValueOnce({ data: { protectReviewEdits: JSON.stringify({ status: 'ok', tokens: ['[PII_NAME_0002]'] }) } });
    await act(async () => {
      result = await view.current!.applyPending();
    });
    expect(setData).toHaveBeenCalledWith({ inference_result: { name: '[PII_NAME_0002]' } });
    expect(screen.queryByText('Your edits could not be turned into tokens')).toBeNull();
  });
});

describe('a reveal the server cannot answer with values', () => {
  const renderProbe = () => {
    const view: { current: ReturnType<typeof useProtectedValues> | null } = { current: null };
    const Probe = () => {
      view.current = useProtectedValues({
        objectKey: 'doc.pdf',
        sectionId: '1',
        data: tokenized,
        setData: vi.fn(),
        pageIds: [],
        readOnly: false,
      });
      return (
        <div>
          {view.current.controls}
          {view.current.notice}
        </div>
      );
    };
    renderWithIntl(<Probe />);
    return view;
  };

  it('says the values are unavailable rather than expired when nothing is stored', async () => {
    graphql.mockResolvedValueOnce({ data: { revealProtectedValues: JSON.stringify({ status: 'unavailable' }) } });
    renderProbe();
    await act(async () => {
      screen.getByRole('checkbox').click();
    });
    expect(screen.getByText('Real values are not available')).toBeTruthy();
    expect(screen.queryByText('Real values are no longer available')).toBeNull();
  });

  it('withdraws the toggle when the profile has no value protection', async () => {
    graphql.mockResolvedValueOnce({ data: { revealProtectedValues: JSON.stringify({ status: 'not_protected' }) } });
    renderProbe();
    await act(async () => {
      screen.getByRole('checkbox').click();
    });
    expect(screen.getByText(/not set up for this document/)).toBeTruthy();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText('Real values could not be shown')).toBeNull();
  });
});

describe('an Apply edits the profile can no longer answer', () => {
  it('withdraws the view instead of offering a retry', async () => {
    const setData = vi.fn();
    const view: { current: ReturnType<typeof useProtectedValues> | null } = { current: null };
    const Probe = () => {
      view.current = useProtectedValues({
        objectKey: 'doc.pdf',
        sectionId: '1',
        data: tokenized,
        setData,
        pageIds: [],
        readOnly: false,
      });
      return (
        <div>
          {view.current.controls}
          {view.current.notice}
        </div>
      );
    };
    graphql.mockResolvedValueOnce({ data: { revealProtectedValues: JSON.stringify({ status: 'ok', content: revealed, pageImages: {} }) } });
    renderWithIntl(<Probe />);
    await act(async () => {
      screen.getByRole('checkbox').click();
    });
    act(() => view.current!.setData(edited));
    graphql.mockResolvedValueOnce({ data: { protectReviewEdits: JSON.stringify({ status: 'not_protected' }) } });
    await act(async () => {
      await view.current!.applyPending();
    });
    expect(setData).not.toHaveBeenCalled();
    expect(view.current!.shown).toBe(false);
    expect(view.current!.applyFailed).toBe(false);
    expect(screen.getByText(/not set up for this document/)).toBeTruthy();
    expect(screen.getByText(/were not applied, and trying again will not apply them/)).toBeTruthy();
    expect(screen.queryByText('Your edits could not be turned into tokens')).toBeNull();
  });
});

describe('an Apply edits that fails the same way every time', () => {
  it('closes the view instead of offering a retry', async () => {
    const setData = vi.fn();
    const view: { current: ReturnType<typeof useProtectedValues> | null } = { current: null };
    // `alias` holds a bracket-less token the server restores but the view does not
    // recognise as one; `name` holds an ordinary token, so the toggle is offered.
    const held = { inference_result: { name: '[PII_NAME_0001]', alias: 'PII_NAME_0002' } };
    const shownValues = { inference_result: { name: 'Jane Smith', alias: 'Janie' } };
    const Probe = () => {
      view.current = useProtectedValues({ objectKey: 'doc.pdf', sectionId: '1', data: held, setData, pageIds: [], readOnly: false });
      return (
        <div>
          {view.current.controls}
          {view.current.notice}
        </div>
      );
    };
    graphql.mockResolvedValueOnce({
      data: { revealProtectedValues: JSON.stringify({ status: 'ok', content: shownValues, pageImages: {} }) },
    });
    renderWithIntl(<Probe />);
    await act(async () => {
      screen.getByRole('checkbox').click();
    });
    act(() => view.current!.setData({ inference_result: { name: 'Jane Smith', alias: 'Jan' } }));
    await act(async () => {
      await view.current!.applyPending();
    });
    expect(setData).not.toHaveBeenCalled();
    expect(view.current!.shown).toBe(false);
    expect(view.current!.applyFailed).toBe(false);
    expect(screen.getByText(/were not applied, and trying again will not apply them/)).toBeTruthy();
    expect(screen.queryByText(/Try again, or ask an administrator/)).toBeNull();
  });
});

describe('a reveal on more pages than the view returns originals for', () => {
  it('says how many pages have no original image', async () => {
    const view: { current: ReturnType<typeof useProtectedValues> | null } = { current: null };
    const Probe = () => {
      view.current = useProtectedValues({
        objectKey: 'doc.pdf',
        sectionId: '1',
        data: tokenized,
        setData: vi.fn(),
        pageIds: ['1'],
        readOnly: false,
      });
      return (
        <div>
          {view.current.controls}
          {view.current.originalPages}
        </div>
      );
    };
    graphql.mockResolvedValueOnce({
      data: {
        revealProtectedValues: JSON.stringify({ status: 'ok', content: revealed, pageImages: { '1': 'https://x' }, pageImagesOmitted: 3 }),
      },
    });
    renderWithIntl(<Probe />);
    await act(async () => {
      screen.getByRole('checkbox').click();
    });
    expect(screen.getByText(/3 more pages have no original image here/)).toBeTruthy();
  });
});
