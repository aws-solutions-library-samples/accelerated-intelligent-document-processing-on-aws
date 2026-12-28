// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Who is offered "Show real values": a PiiRevealer member, on a section that holds a
 * token. A section with one version (no tokens) shows no toggle, and nobody outside
 * the group sees one.
 */
import { screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const role = vi.hoisted(() => ({ groups: [] as string[] }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));

import { useProtectedValues } from '../protected-values';

const Harness = ({ data }: { data: Record<string, unknown> }) => {
  const view = useProtectedValues({ objectKey: 'doc.pdf', sectionId: '1', data, setData: () => {}, pageIds: ['1'], readOnly: false });
  return <div>{view.controls}</div>;
};

const tokenized = { inference_result: { name: '[PII_NAME_0001]' } };
const plain = { inference_result: { name: 'Jane' } };

describe('the Show real values toggle', () => {
  it('is offered to a PiiRevealer on a tokenized section', () => {
    role.groups = ['Reviewer', 'PiiRevealer'];
    renderWithIntl(<Harness data={tokenized} />);
    expect(screen.getByText('Show real values')).toBeTruthy();
  });

  it('is not offered outside the PiiRevealer group', () => {
    role.groups = ['Reviewer', 'Admin'];
    renderWithIntl(<Harness data={tokenized} />);
    expect(screen.queryByText('Show real values')).toBeNull();
  });

  it('is not offered on a section with no tokens', () => {
    role.groups = ['Reviewer', 'PiiRevealer'];
    renderWithIntl(<Harness data={plain} />);
    expect(screen.queryByText('Show real values')).toBeNull();
  });
});

describe('the save contract', () => {
  it('reports no pending edits and hands the working copy to Save when nothing was revealed', async () => {
    role.groups = ['Reviewer', 'PiiRevealer'];
    let view: ReturnType<typeof useProtectedValues> | null = null;
    const Probe = () => {
      view = useProtectedValues({
        objectKey: 'doc.pdf',
        sectionId: '1',
        data: tokenized,
        setData: () => {},
        pageIds: ['1'],
        readOnly: false,
      });
      return null;
    };
    renderWithIntl(<Probe />);
    expect(view!.pendingEdits).toBe(false);
    expect(view!.blocksSectionChange).toBeNull();
    await expect(view!.applyPending()).resolves.toBe(tokenized);
  });
});
