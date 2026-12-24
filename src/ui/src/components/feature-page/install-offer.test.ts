// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import { entitlementKnownFromCatalog, notInstalledViewOf, pageOffersInstall, type InstallOfferInput } from './install-offer';

const base: InstallOfferInput = {
  installed: false,
  catalogEntry: { availableInRegion: true, terraformUnavailable: null },
  entitlementState: 'ACTIVE',
  isAdmin: true,
};

describe('notInstalledViewOf', () => {
  it('is null once installed', () => {
    expect(notInstalledViewOf({ ...base, installed: true })).toBeNull();
  });

  it('puts the Region before the entitlement', () => {
    expect(notInstalledViewOf({ ...base, catalogEntry: { availableInRegion: false }, entitlementState: 'NONE' })).toBe('not-in-region');
  });

  it.each(['NONE', 'EXPIRED', null, undefined] as const)('asks for a subscription when the verdict is %s', (state) => {
    expect(notInstalledViewOf({ ...base, entitlementState: state })).toBe('subscription-required');
  });

  it('offers the prompt to an Admin and the waiting view to everyone else', () => {
    expect(notInstalledViewOf(base)).toBe('install-prompt');
    expect(notInstalledViewOf({ ...base, isAdmin: false })).toBe('awaiting-admin');
  });
});

describe('pageOffersInstall', () => {
  it('is true only for the install prompt on a host that can install the release', () => {
    expect(pageOffersInstall(base)).toBe(true);
    expect(pageOffersInstall({ ...base, isAdmin: false })).toBe(false);
    expect(pageOffersInstall({ ...base, entitlementState: null })).toBe(false);
    expect(pageOffersInstall({ ...base, catalogEntry: { availableInRegion: true, terraformUnavailable: 'No module.' } })).toBe(false);
  });
});

describe('entitlementKnownFromCatalog', () => {
  it('knows only that an explicitly open-source extension is entitled', () => {
    expect(entitlementKnownFromCatalog({ source: 'oss' })).toBe('ACTIVE');
    expect(entitlementKnownFromCatalog({ source: 'marketplace' })).toBeNull();
    expect(entitlementKnownFromCatalog({ source: null })).toBeNull();
    expect(entitlementKnownFromCatalog(null)).toBeNull();
  });
});
