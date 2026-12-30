// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import {
  availableRegionsOf,
  entitlementKnownFromCatalog,
  installedHasUpdate,
  notInstalledViewOf,
  pageOffersInstall,
  pageOffersUpdate,
  type InstallOfferInput,
  type UpdateOfferInput,
} from './install-offer';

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

describe('installedHasUpdate', () => {
  it('needs both the server verdict and a version to name', () => {
    expect(installedHasUpdate({ updateAvailable: true, latestVersion: '0.6.0' })).toBe(true);
    expect(installedHasUpdate({ updateAvailable: true, latestVersion: null })).toBe(false);
    expect(installedHasUpdate({ updateAvailable: false, latestVersion: '0.6.0' })).toBe(false);
    expect(installedHasUpdate(null)).toBe(false);
  });
});

describe('pageOffersUpdate', () => {
  const update: UpdateOfferInput = {
    installed: { updateAvailable: true, latestVersion: '0.6.0' },
    entitlementState: 'ACTIVE',
    isAdmin: true,
    terraformUnavailable: null,
  };

  it('is true for an Admin with an active subscription on a host that can install the release', () => {
    expect(pageOffersUpdate(update)).toBe(true);
  });

  it.each(['NONE', 'EXPIRED', null, undefined] as const)('is false when the verdict is %s', (state) => {
    // The page shows the expired view or asks for a subscription; unknown is not entitled.
    expect(pageOffersUpdate({ ...update, entitlementState: state })).toBe(false);
  });

  it('is false where the Terraform host cannot install the release', () => {
    expect(pageOffersUpdate({ ...update, terraformUnavailable: 'No Terraform module.' })).toBe(false);
  });

  it('is false for someone who is not an Admin, and when there is nothing to update', () => {
    expect(pageOffersUpdate({ ...update, isAdmin: false })).toBe(false);
    expect(pageOffersUpdate({ ...update, installed: { updateAvailable: false, latestVersion: '0.6.0' } })).toBe(false);
    expect(pageOffersUpdate({ ...update, installed: null })).toBe(false);
  });
});

describe('availableRegionsOf', () => {
  it('drops the null items the schema allows in the list', () => {
    expect(availableRegionsOf({ availableRegions: ['us-east-1', null, '', 'eu-west-1'] })).toEqual(['us-east-1', 'eu-west-1']);
  });

  it('is empty for a missing entry or list', () => {
    expect(availableRegionsOf(null)).toEqual([]);
    expect(availableRegionsOf(undefined)).toEqual([]);
    expect(availableRegionsOf({ availableRegions: null })).toEqual([]);
    expect(availableRegionsOf({})).toEqual([]);
  });
});
