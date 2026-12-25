// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Snippets to splice into `src/ui/src/components/genaiidp-layout/navigation.tsx`.
 *
 * The feature platform menu is **always visible** (per the locked plan) even
 * when no features are installed — the section always starts with a "Browse
 * catalog" link to /features (no id), which renders the catalog browser. It's
 * styled (italic + search icon) so it reads as the catalog entry point rather
 * than another extension. Each feature adds a sub-link below it.
 *
 * Which features get nav links:
 *   - every **installed** feature (always, even if removed from the catalog —
 *     so the user can still reach the page to uninstall an orphaned feature);
 *   - catalog-only (published, not yet installed) features whose catalog entry
 *     has `showInNav !== false`. The bundled reference samples publish
 *     `showInNav: false` (from their feature.yaml), so they're discoverable
 *     via "Browse catalog" only until installed.
 */

import React from 'react';
import Badge from '@cloudscape-design/components/badge';
import Popover from '@cloudscape-design/components/popover';
import Box from '@cloudscape-design/components/box';
import type { SideNavigationProps } from '@cloudscape-design/components';
import { defineMessages, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';
import type { CatalogFeature, InstalledFeature } from '../../types/feature-platform';
import { FEATURES_PATH_PREFIX, featureDetailHref } from '../../routes/constants';
import { entitlementKnownFromCatalog, installedHasUpdate, pageOffersInstall, pageOffersUpdate } from '../feature-page/install-offer';
import { extensionDisplayName } from '../feature-page/catalog-translations';
import { catalogSourceIs } from '../../types/feature-platform';

export const FEATURES_SECTION_ID = 'idp-feature-platform';

export const COMING_SOON_HREF = '#extension-coming-soon';

/** The "Browse catalog" link, always first in the section: the navigation finds the section by it. */
export const BROWSE_CATALOG_HREF = `#${FEATURES_PATH_PREFIX}`;

const messages = defineMessages<{
  section: NoMessageValues;
  browseCatalog: NoMessageValues;
  comingSoon: NoMessageValues;
  notInRegion: NoMessageValues;
  install: NoMessageValues;
  update: NoMessageValues;
  notInstalled: NoMessageValues;
  updateAvailable: NoMessageValues;
  marketplaceSubscriptionNote: NoMessageValues;
}>({
  section: {
    id: 'navigation.extensions.section',
    defaultMessage: 'Extensions',
    description: 'Side navigation section that lists the installed extensions and the ones the catalog offers.',
  },
  browseCatalog: {
    id: 'navigation.extensions.browseCatalog',
    defaultMessage: 'Browse catalog',
    description: 'First link of the Extensions section of the side navigation, to the catalog browser that lists every extension.',
  },
  comingSoon: {
    id: 'navigation.extensions.comingSoon',
    defaultMessage: 'Coming soon',
    description: 'Badge next to an extension announced in the Extensions section of the side navigation but not published yet.',
  },
  notInRegion: {
    id: 'navigation.extensions.notInRegion',
    defaultMessage: 'Not in this Region',
    description:
      'Badge next to an extension in the Extensions section of the side navigation that is not published for the AWS Region of this deployment, so it cannot be installed here.',
  },
  install: {
    id: 'navigation.extensions.install',
    defaultMessage: 'Install',
    description:
      'Badge, for an Admin, next to an extension in the Extensions section of the side navigation that is not installed yet and whose page offers an install button.',
  },
  update: {
    id: 'navigation.extensions.update',
    defaultMessage: 'Update',
    description:
      'Badge, for an Admin, next to an installed extension in the Extensions section of the side navigation whose catalog has a newer version and whose page offers an update button.',
  },
  notInstalled: {
    id: 'navigation.extensions.notInstalled',
    defaultMessage: 'Not installed',
    description:
      'Badge next to an extension in the Extensions section of the side navigation that is not installed yet, shown in place of Install when the user cannot install it from its page: they are not an Admin, the extension needs an AWS Marketplace subscription, or the host cannot install this release.',
  },
  updateAvailable: {
    id: 'navigation.extensions.updateAvailable',
    defaultMessage: 'Update available',
    description:
      'Badge next to an installed extension in the Extensions section of the side navigation whose catalog has a newer version, shown in place of Update when the user cannot update it from its page: they are not an Admin, the subscription is not known to be active, or the host cannot install the newer release.',
  },
  marketplaceSubscriptionNote: {
    id: 'navigation.extensions.marketplaceSubscriptionNote',
    defaultMessage: 'Requires an AWS Marketplace subscription.',
    description:
      'Sentence appended to the hover text of a not-yet-installed marketplace extension in the Extensions section of the side navigation.',
  },
});

type NavIntl = Pick<IntlShape, 'formatMessage'>;

/** The label in the UI's language; without `intl` (callers outside the navigation, tests) the English source text. */
const labelOf = (message: TypedMessageDescriptor<NoMessageValues>, intl?: NavIntl): string =>
  intl ? intl.formatMessage(message) : String(message.defaultMessage);

const COMING_SOON_EXTENSIONS: { displayName: string; description: string }[] = [];

/**
 * Lifecycle status of a feature, used to choose the nav badge:
 *   - 'unavailable' — a marketplace extension that isn't published for this
 *                     Region, so it cannot be installed here at all. Outranks
 *                     'install', because installing could not succeed.
 *   - 'install'   — not installed. The nav never claims a subscription state
 *                   (see `statusOf`); `buildStatusInfo` shows Install only where
 *                   the extension's page offers an install button, and Not
 *                   installed everywhere else.
 *   - 'update'    — installed at an older version than the catalog latest.
 *                   `buildStatusInfo` shows Update only where the page offers
 *                   an update button, and Update available everywhere else.
 *   - 'ready'     — installed and up to date
 */
type FeatureStatus = 'unavailable' | 'install' | 'update' | 'ready';

/**
 * Merged nav entry used internally by the builder. `installed === null` means
 * the feature is catalog-only (not yet installed in this stack).
 */
interface NavEntry {
  featureId: string;
  displayName: string;
  description: string | null;
  source: 'oss' | 'marketplace';
  /** `null` when the feature is catalog-only (not installed). */
  installed: InstalledFeature | null;
  /** True when installed at an older version than the published latest (the page's own test). */
  updateAvailable: boolean;
  /** False only when the catalog says this extension isn't published here. */
  availableInRegion: boolean;
  /** The catalog entry, when there is one: the page's install decision reads it. */
  catalogEntry: CatalogFeature | null;
}

function statusOf(entry: NavEntry): FeatureStatus {
  if (entry.installed) return entry.updateAvailable ? 'update' : 'ready';
  // Region availability is checked before subscription: an extension that isn't
  // published for this Region can't be installed even with a valid subscription,
  // so prompting to subscribe would dead-end.
  if (!entry.availableInRegion) return 'unavailable';
  // Not installed — and the nav says nothing about the subscription, for either
  // source.
  //
  // This used to infer "marketplace + not installed ⇒ not subscribed" and show a
  // 'Subscribe' badge. The inference is simply wrong for a customer who has
  // already paid: they saw "Subscription active" on the feature page and
  // "Subscribe" in the nav at the same time. The nav cannot resolve entitlement
  // — it is built from listInstalledFeatures + listCatalogFeatures, and neither
  // carries an entitlement verdict, by design: the verdict comes from
  // checkFeatureEntitlement, which is per-feature and (for `marketplace-live`)
  // calls the AWS Marketplace Agreement API. Fanning that out across every
  // catalog entry on every page render, to choose one word on a badge, would put
  // a real Marketplace API call on the critical path of the whole application.
  //
  // So the nav states what it actually knows. Whether the next step is
  // subscribing or installing is resolved on the feature page, which has the
  // verdict and is where the user is going anyway. The badge names the Install
  // action only where the catalog alone settles that the page offers it (an
  // open-source extension the host can install); see buildStatusInfo.
  return 'install';
}

function mergeEntries(installed: InstalledFeature[], catalog: CatalogFeature[]): NavEntry[] {
  const byId = new Map<string, NavEntry>();
  const catalogById = new Map(catalog.map((c) => [c.featureId, c]));

  // Seed with installed features — these always show, even if they've been
  // removed from the catalog (so the user can still navigate to the page
  // to uninstall or see an "orphaned" feature).
  for (const f of installed) {
    const c = catalogById.get(f.featureId);
    byId.set(f.featureId, {
      featureId: f.featureId,
      displayName: extensionDisplayName(f, c, f.featureId),
      description: c?.description ?? null,
      source: catalogSourceIs(c?.source, 'marketplace') ? 'marketplace' : 'oss',
      installed: f,
      updateAvailable: installedHasUpdate(f),
      // An installed feature demonstrably works here, whatever the catalog now
      // says about this Region.
      availableInRegion: true,
      catalogEntry: c ?? null,
    });
  }

  // Overlay catalog: add not-yet-installed features that opted into nav
  // visibility (showInNav !== false; absent means true). Features with
  // showInNav: false — the bundled reference samples — stay off the nav
  // until installed and are discoverable via "Browse catalog".
  for (const c of catalog) {
    if (!byId.has(c.featureId) && c.showInNav !== false) {
      byId.set(c.featureId, {
        featureId: c.featureId,
        displayName: c.displayName,
        description: c.description ?? null,
        source: catalogSourceIs(c.source, 'marketplace') ? 'marketplace' : 'oss',
        installed: null,
        updateAvailable: false,
        // Absent on an older host → treat as available rather than inventing a
        // restriction we can't substantiate.
        availableInRegion: c.availableInRegion !== false,
        catalogEntry: c,
      });
    }
  }

  return Array.from(byId.values()).sort((a, b) => a.displayName.toLowerCase().localeCompare(b.displayName.toLowerCase()));
}

// Badge message + colour per lifecycle status. 'ready' renders no badge (clean
// nav for the common installed-and-current case); status is implied by the
// absence of a CTA badge plus the hover description.
const STATUS_BADGE: Record<FeatureStatus, { message: TypedMessageDescriptor<NoMessageValues>; color: 'blue' | 'grey' | 'red' } | null> = {
  // Not published for this Region — cannot be installed here at all, so don't
  // invite a subscription that couldn't be used.
  unavailable: { message: messages.notInRegion, color: 'red' },
  // "Install" rather than "Deploy" or "Set up" to match the vocabulary used
  // everywhere else for this step: InstallPrompt, "Awaiting installation",
  // listInstalledFeatures, the InstalledFeatures table.
  install: { message: messages.install, color: 'blue' },
  update: { message: messages.update, color: 'blue' },
  ready: null,
};

/**
 * Same two states, worded for someone who cannot act on them. Colour is kept from
 * STATUS_BADGE so the extension still reads as "not current" at a glance — it is the
 * imperative that misleads, not the emphasis.
 */
const NON_ADMIN_BADGE_MESSAGE: Partial<Record<FeatureStatus, TypedMessageDescriptor<NoMessageValues>>> = {
  install: messages.notInstalled,
  update: messages.updateAvailable,
};

/**
 * Build the `info` ReactNode for a nav entry: a status badge (when the feature
 * needs action) wrapped in a Popover that reveals the feature's description on
 * hover/focus. When there's no badge AND no description there's nothing to
 * show, so we return undefined.
 */
function buildStatusInfo(entry: NavEntry, canInstall: boolean, intl?: NavIntl): React.ReactNode {
  const status = statusOf(entry);
  const badgeSpec = STATUS_BADGE[status];
  // "Install" and "Update" name an action only an Admin can take (subscribeFeature is
  // Admin-only, and the feature page routes everyone else to AwaitingAdminInstall). For
  // the rest, the same lifecycle state is said as a state rather than an invitation —
  // which is all this badge claims to do anyway, per the note above.
  //
  // "Install" also needs the page to offer an install control, which it does only
  // once the extension is entitled and the host can install the release. That is
  // decided by the page's own function, given what the nav knows: the catalog, and
  // no entitlement verdict for a Marketplace extension (see statusOf), which the
  // function reads as not entitled. Where the page would show Subscribe or a
  // reason it cannot install, the badge states the state instead of the action.
  const offersInstall =
    status === 'install' &&
    pageOffersInstall({
      installed: false,
      catalogEntry: entry.catalogEntry,
      entitlementState: entitlementKnownFromCatalog(entry.catalogEntry),
      isAdmin: canInstall,
    });
  // "Update" likewise needs the page's update button, which it shows only with an
  // active subscription and on a host that can install the newer release. Without
  // an entitlement verdict (a Marketplace extension) the function reads the state as
  // not entitled, as for Install, so the badge says "Update available".
  const offersUpdate =
    status === 'update' &&
    pageOffersUpdate({
      installed: entry.installed,
      entitlementState: entitlementKnownFromCatalog(entry.catalogEntry),
      isAdmin: canInstall,
      terraformUnavailable: entry.catalogEntry?.terraformUnavailable,
    });
  const statesOnly = status === 'install' ? !offersInstall : status === 'update' && !offersUpdate;
  const badgeMessage = statesOnly ? NON_ADMIN_BADGE_MESSAGE[status] : badgeSpec?.message;
  const badge = badgeSpec && badgeMessage ? React.createElement(Badge, { color: badgeSpec.color }, labelOf(badgeMessage, intl)) : null;

  // A not-yet-installed marketplace extension needs a subscription at some point,
  // and the badge no longer says so. Note it in the hover text instead: the nav
  // can honestly say a subscription is REQUIRED (a property of the extension,
  // straight from the catalog) without claiming whether this customer HAS one,
  // which is the verdict it cannot see.
  const needsSubscriptionNote = status === 'install' && entry.source === 'marketplace';
  const hoverText = needsSubscriptionNote
    ? [entry.description, labelOf(messages.marketplaceSubscriptionNote, intl)].filter(Boolean).join(' ')
    : entry.description;

  if (!hoverText) {
    return badge ?? undefined;
  }

  // Popover trigger: the badge if present, else a small "info" affordance so
  // a description is always discoverable even for 'ready' features.
  const trigger = badge ?? React.createElement(Box, { color: 'text-status-info', fontSize: 'body-s' }, 'ⓘ');
  return React.createElement(
    Popover,
    {
      header: entry.displayName,
      content: hoverText,
      triggerType: 'text',
      dismissButton: false,
      position: 'right',
      size: 'small',
    },
    trigger,
  );
}

/**
 * Returns a SideNavigation section starting with a "Browse catalog" link to
 * /features (the catalog browser that lists everything), then — separated by
 * a divider — installed features plus nav-visible (showInNav !== false)
 * catalog features. Always returns a non-empty section (even when both lists
 * are empty) so the menu entry is visible to all roles.
 *
 * Use in navigation.tsx like:
 *
 *   const { features: installed } = useInstalledFeatures();
 *   const { features: catalog } = useCatalogFeatures();
 *   const featureSection = useMemo(
 *     () => buildFeaturesNavSection(installed, catalog),
 *     [installed, catalog],
 *   );
 */
function comingSoonItems(installed: InstalledFeature[], intl?: NavIntl): SideNavigationProps.Link[] {
  const installedIds = new Set(installed.map((f) => f.featureId));
  return COMING_SOON_EXTENSIONS.filter((c) => !installedIds.has(c.displayName)).map(
    (c) =>
      ({
        type: 'link',
        text: c.displayName,
        href: COMING_SOON_HREF,
        info: React.createElement(
          Popover,
          {
            header: c.displayName,
            content: c.description,
            triggerType: 'text',
            dismissButton: false,
            position: 'right',
            size: 'small',
          },
          React.createElement(Badge, { color: 'grey' }, labelOf(messages.comingSoon, intl)),
        ),
      }) as SideNavigationProps.Link,
  );
}

export function buildFeaturesNavSection(
  installed: InstalledFeature[],
  catalog: CatalogFeature[] = [],
  /* Defaults to true so existing callers and tests keep the admin wording; only the
     nav, which knows the role, narrows it. */
  canInstall = true,
  /** Formats the section's own labels and badges; without it they are the English source text. */
  intl?: NavIntl,
): SideNavigationProps.Section {
  const entries = mergeEntries(installed, catalog);

  const items: SideNavigationProps.Item[] = entries.map(
    (e) =>
      ({
        type: 'link',
        text: e.displayName,
        href: featureDetailHref(e.featureId),
        // `info` is a ReactNode (NOT a descriptor object — passing
        // { type: 'badge', ... } crashes React with error #31). We render a
        // status badge, wrapped in a Popover so hovering shows the feature's
        // description. The actual action (Subscribe / Install / Update) lives
        // on the feature page; the nav badge only communicates status.
        info: buildStatusInfo(e, canInstall, intl),
      }) as SideNavigationProps.Link,
  );

  // The catalog entry point always comes first: /features (no id) renders the
  // catalog browser, which lists every extension — including reference samples
  // with showInNav: false that have no nav links of their own. The italic
  // treatment (so it reads as the catalog browser, not just another extension
  // in the list) is applied in navigation.css via an `a[href='#/features']`
  // selector (Cloudscape nav links expose no per-item className hook).
  const browseCatalog: SideNavigationProps.Link = {
    type: 'link',
    text: labelOf(messages.browseCatalog, intl),
    href: BROWSE_CATALOG_HREF,
  };

  const extensionItems = [...items, ...comingSoonItems(installed, intl)];

  return {
    type: 'section',
    // "(Preview)" signals that the extension framework is still being built out —
    // there are no production extensions to install yet beyond the bundled demo.
    text: labelOf(messages.section, intl),
    items: extensionItems.length > 0 ? [browseCatalog, ...extensionItems] : [browseCatalog],
  };
}
