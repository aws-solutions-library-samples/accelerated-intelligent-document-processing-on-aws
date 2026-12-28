// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/** A reviewer is shown a page's review image when a hook set one, never the model's placeholder. */
import { describe, expect, it } from 'vitest';

import { displayImageUri } from '../page-image-uri';

describe('displayImageUri', () => {
  it('prefers the review image', () => {
    expect(displayImageUri({ ImageUri: 's3://b/p/1/image.jpg', ReviewImageUri: 's3://b/p/1/review-image.jpg' })).toBe(
      's3://b/p/1/review-image.jpg',
    );
  });

  it('falls back to the page image when there is no review image', () => {
    expect(displayImageUri({ ImageUri: 's3://b/p/1/image.jpg', ReviewImageUri: null })).toBe('s3://b/p/1/image.jpg');
    expect(displayImageUri({ ImageUri: 's3://b/p/1/image.jpg' })).toBe('s3://b/p/1/image.jpg');
  });

  it('is undefined for a page with no image', () => {
    expect(displayImageUri({})).toBeUndefined();
    expect(displayImageUri(null)).toBeUndefined();
  });
});
