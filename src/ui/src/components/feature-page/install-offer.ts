// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Which view an extension's page shows while the extension is not installed, and
 * whether that view offers an install control.
 *
 * The page (`FeaturePage`) and the side navigation's Install badge both answer from
 * here, so the badge cannot invite an action the page it links to does not offer.
 * The navigation used to decide on its own, from installed-or-not and the Region,
 * and showed Install beside Marketplace extensions whose page offered only
 * Subscribe.
 */

import type { CatalogFeature, FeatureEntitlementState } from '../../types/feature-platform';

/** The page's view of an extension that is not installed. */
export type NotInstalledView = 'not-in-region' | 'subscription-required' | 'install-prompt' | 'awaiting-admin';

export interface InstallOfferInput {
  installed: boolean;
  catalogEntry: Pick<CatalogFeature, 'availableInRegion' | 'terraformUnavailable'> | null | undefined;
  /**
   * The entitlement verdict, or `null` when the caller does not know it. Unknown is
   * treated as not entitled: the page shows Subscribe until a verdict says otherwise,
   * so a caller without one must not promise Install.
   */
  entitlementState: FeatureEntitlementState | null | undefined;
  isAdmin: boolean;
}

/**
 * The view the page shows for an extension that is not installed, or `null` once it
 * is installed. The order is the page's: Region first (a subscription could not be
 * used here), then the entitlement, then the role.
 */
export function notInstalledViewOf({ installed, catalogEntry, entitlementState, isAdmin }: InstallOfferInput): NotInstalledView | null {
  if (installed) return null;
  if (catalogEntry?.availableInRegion === false) return 'not-in-region';
  if (entitlementState !== 'ACTIVE') return 'subscription-required';
  return isAdmin ? 'install-prompt' : 'awaiting-admin';
}

/**
 * True when the page shows an install button: the install prompt, on a host that
 * can install this release. On a Terraform host whose catalog says the release
 * cannot be installed there, the prompt shows that reason instead of the button.
 */
export function pageOffersInstall(input: InstallOfferInput): boolean {
  return notInstalledViewOf(input) === 'install-prompt' && !input.catalogEntry?.terraformUnavailable;
}

/**
 * The entitlement verdict that is known without asking the server, from the catalog
 * alone: an open-source extension is always ACTIVE (`check_feature_entitlement`
 * answers ACTIVE for a catalog `source` of exactly `oss`, before any other check).
 * Anything else, a Marketplace extension or a missing catalog entry, needs the
 * per-extension check, so the answer is `null` (unknown).
 */
export function entitlementKnownFromCatalog(
  catalogEntry: Pick<CatalogFeature, 'source'> | null | undefined,
): FeatureEntitlementState | null {
  return catalogEntry?.source === 'oss' ? 'ACTIVE' : null;
}
