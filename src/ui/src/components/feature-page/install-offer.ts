// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Which view an extension's page shows while the extension is not installed, and
 * whether the page offers an install control or, once installed, an update control.
 *
 * The page (`FeaturePage`) and the side navigation's Install and Update badges all
 * answer from here, so a badge cannot invite an action the page it links to does
 * not offer. The navigation used to decide on its own, from installed-or-not, the
 * Region and the catalog's version, and showed Install beside Marketplace
 * extensions whose page offered only Subscribe, and Update beside extensions whose
 * page offered no update button.
 */

import type { CatalogFeature, FeatureEntitlementState, InstalledFeature } from '../../types/feature-platform';
import { catalogSourceIs } from '../../types/feature-platform';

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
  return catalogSourceIs(catalogEntry?.source, 'oss') ? 'ACTIVE' : null;
}

export interface UpdateOfferInput {
  /** The installed extension, or `null` when it is not installed. */
  installed: Pick<InstalledFeature, 'updateAvailable' | 'latestVersion'> | null | undefined;
  /**
   * The entitlement verdict, or `null` when the caller does not know it. As for
   * Install, unknown is treated as not entitled: without a verdict the page shows
   * Subscribe, and with an expired one the expired view, neither of which offers an
   * update.
   */
  entitlementState: FeatureEntitlementState | null | undefined;
  isAdmin: boolean;
  /**
   * On a Terraform host, why the latest release cannot be installed there; the page
   * then shows that reason in place of the update button. Null or absent elsewhere.
   */
  terraformUnavailable: string | null | undefined;
}

/**
 * True when an installed extension is behind the published release: the server's
 * `updateAvailable`, which compares versions properly, with a latest version to
 * name. The page shows its update notice only then.
 */
export function installedHasUpdate(installed: Pick<InstalledFeature, 'updateAvailable' | 'latestVersion'> | null | undefined): boolean {
  return !!installed?.updateAvailable && !!installed.latestVersion;
}

/**
 * True when the page shows an update button: the extension is installed and
 * behind the published release, the subscription is active (the page shows the
 * expired view, or asks for a subscription, otherwise), the user is an Admin, and
 * the host can install the latest release.
 */
export function pageOffersUpdate({ installed, entitlementState, isAdmin, terraformUnavailable }: UpdateOfferInput): boolean {
  return installedHasUpdate(installed) && entitlementState === 'ACTIVE' && isAdmin && !terraformUnavailable;
}

/**
 * The Regions a catalog entry says the extension is published to. The schema types
 * the list as `[String]`, so an item may be null; null and empty items are dropped.
 * Empty when the entry is missing or sends no list (an open-source extension, or
 * an older host).
 */
export function availableRegionsOf(catalogEntry: Pick<CatalogFeature, 'availableRegions'> | null | undefined): string[] {
  return (catalogEntry?.availableRegions ?? []).filter((region): region is string => typeof region === 'string' && region !== '');
}
