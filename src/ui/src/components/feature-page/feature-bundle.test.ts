// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest';

import { buildBundleUrl } from './feature-bundle';

describe('buildBundleUrl', () => {
  // An absolute `/features/...` URL ignores the `/api/` prefix the web UI is served under
  // with API Gateway hosting, where it answers 403; relative to index.html it resolves
  // under `/` on CloudFront and under `/api/` on API Gateway.
  it.each([
    ['features/docs-by-status/v0.2.2', './features/docs-by-status/v0.2.2/ui-bundle.js'],
    ['/features/docs-by-status/v0.2.2', './features/docs-by-status/v0.2.2/ui-bundle.js'],
    ['/features/docs-by-status/v0.2.2/', './features/docs-by-status/v0.2.2/ui-bundle.js'],
  ])('maps %s to a URL relative to index.html', (path, expected) => {
    expect(buildBundleUrl(path)).toBe(expected);
  });

  it.each([
    ['https://d111111abcdef8.cloudfront.net/', 'https://d111111abcdef8.cloudfront.net/features/f/v1/ui-bundle.js'],
    [
      'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api/',
      'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api/features/f/v1/ui-bundle.js',
    ],
    [
      'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api/index.html',
      'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api/features/f/v1/ui-bundle.js',
    ],
  ])('resolves under the hosting prefix of %s', (page, expected) => {
    expect(new URL(buildBundleUrl('/features/f/v1'), page).href).toBe(expected);
  });
});
