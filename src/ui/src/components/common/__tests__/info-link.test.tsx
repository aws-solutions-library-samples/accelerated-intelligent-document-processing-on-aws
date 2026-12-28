// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { InfoLink } from '../info-link';
import { TableHeader } from '../table';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

// Cloudscape names an info link beside a heading with `aria-labelledby` naming the link
// itself, a hidden ":" and the heading, so a browser reads "Info: <title>". Testing
// Library's name computation (dom-accessibility-api) drops the hidden ":", so the pattern
// allows anything but a word between the two halves; what it must not allow is a missing
// "Info". Every reference must resolve.
describe('InfoLink accessible name', () => {
  it('names the heading it gives information about, beside a table title', () => {
    render(<TableHeader title="Documents" updateTools={() => undefined} />, { wrapper: English });

    const link = screen.getByRole('button', { name: /^Info\W*Documents$/ });
    const refs = (link.getAttribute('aria-labelledby') ?? '').split(/\s+/).filter(Boolean);
    expect(refs).toHaveLength(3);
    for (const ref of refs) {
      expect(document.getElementById(ref), `aria-labelledby reference ${ref}`).not.toBeNull();
    }
  });

  it('keeps a caller-supplied id, and the name still resolves through it', () => {
    render(<InfoLink id="documents-info" onFollow={() => undefined} />, { wrapper: English });

    const link = screen.getByRole('button', { name: 'Info' });
    expect(link.id).toBe('documents-info');
  });

  it('gives the link an id when the caller supplies none', () => {
    render(<InfoLink onFollow={() => undefined} />, { wrapper: English });

    expect(screen.getByRole('button', { name: 'Info' }).id).not.toBe('');
  });
});
