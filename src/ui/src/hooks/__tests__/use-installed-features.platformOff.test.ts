// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * isFeaturePlatformOff tells "this deployment has no feature platform" (the REST
 * dispatcher's 404 NotFound for an operation whose resolver ARN is empty, rethrown by
 * the REST client as `{ errors: [...] }`) from every other failure to read the installed
 * extensions, which the Update available popover must not treat as "no extensions".
 */

import { describe, expect, it } from 'vitest';
import { isFeaturePlatformOff } from '../use-installed-features';

describe('isFeaturePlatformOff', () => {
  it('is true for the dispatcher answer to an operation not routable in this deployment', () => {
    expect(isFeaturePlatformOff({ errors: [{ message: 'unknown operation: listInstalledFeatures', errorType: 'NotFound' }] })).toBe(true);
  });

  it.each([
    ['a missing named resource', { errors: [{ message: 'x', errorType: 'ResourceNotFound' }] }],
    ['a network failure', { errors: [{ message: 'Failed to fetch', errorType: 'NetworkError' }] }],
    ['an HTTP failure', { errors: [{ message: 'Request failed (500)', errorType: 'HttpError' }] }],
    ['a refused call', { errors: [{ message: 'denied', errorType: 'Unauthorized' }] }],
    ['an Error', new Error('NotFound')],
    ['nothing', undefined],
    ['null', null],
    ['an errors field that is not a list', { errors: 'NotFound' }],
  ])('is false for %s', (_label, error) => {
    expect(isFeaturePlatformOff(error)).toBe(false);
  });
});
