// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The class-config fallback chain, which shipped wrong and silently (#662).
 *
 * A baseline with no config stamp fell through to `'default'`, and `'default'`
 * resolves to the built-in preset — so a set of hand-uploaded ground truth was
 * offered the lending-package classes whatever the deployment ran, with the
 * document's real class shown as "Not defined in this config version". Nothing
 * failed and nothing said so, because the config badge was hidden in exactly
 * that case.
 */

import { describe, expect, it } from 'vitest';

import { resolveClassConfigVersion } from '../classConfigVersion';

describe('resolveClassConfigVersion', () => {
  it("prefers the baseline's own stamp over everything else", () => {
    // Those labels were produced by that config, so its class list is the one
    // they can legitimately be changed within — even if the deployment moved on.
    expect(resolveClassConfigVersion('bank-statement-nosplit', 'set-config', 'active-config')).toEqual({
      version: 'bank-statement-nosplit',
      source: 'baseline',
    });
  });

  it("falls back to the test set's declared version when the baseline has no stamp", () => {
    expect(resolveClassConfigVersion(undefined, 'set-config', 'active-config')).toEqual({
      version: 'set-config',
      source: 'testSet',
    });
  });

  it('falls back to a profile named after the test set before the active config', () => {
    // The stack-managed sets declare nothing and are paired with the managed profile
    // of the same name. Falling through to the active profile (`default` on a new
    // stack) offered none of their classes, so the structure controls never appeared.
    const listed = ['default', 'realkie-fcc-verified'];
    expect(resolveClassConfigVersion(undefined, undefined, 'default', 'realkie-fcc-verified', listed)).toEqual({
      version: 'realkie-fcc-verified',
      source: 'testSetName',
    });
    // A declaration still wins over the name.
    expect(resolveClassConfigVersion(undefined, 'set-config', 'default', 'realkie-fcc-verified', listed)).toEqual({
      version: 'set-config',
      source: 'testSet',
    });
  });

  it('ignores the test set name when no listed profile has it', () => {
    // Unlike a declaration the name is a guess, so only a listed profile counts.
    expect(resolveClassConfigVersion(undefined, undefined, 'default', 'my-uploads', ['default'])).toEqual({
      version: 'default',
      source: 'active',
    });
    expect(resolveClassConfigVersion(undefined, undefined, 'default', 'realkie-fcc-verified')).toEqual({
      version: 'default',
      source: 'active',
    });
  });

  it('falls back to the ACTIVE config rather than the built-in preset', () => {
    // The bug. Previously this landed on 'default' — the built-in preset — so an
    // uploaded test set was offered lending-package classes on a deployment
    // running something else entirely.
    expect(resolveClassConfigVersion(undefined, undefined, 'my-deployment-config')).toEqual({
      version: 'my-deployment-config',
      source: 'active',
    });
  });

  it('uses the built-in default only when there is no active version at all', () => {
    expect(resolveClassConfigVersion(undefined, undefined, undefined)).toEqual({
      version: 'default',
      source: 'default',
    });
  });

  it('treats a blank stamp as absent, not as a config named ""', () => {
    // An empty config_version on a baseline is missing data. Honouring it would
    // request a nonexistent config and offer no classes at all.
    expect(resolveClassConfigVersion('', '  ', 'active-config')).toEqual({
      version: 'active-config',
      source: 'active',
    });
    expect(resolveClassConfigVersion(null, null, null)).toEqual({ version: 'default', source: 'default' });
  });
});
