// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import { SpaceBetween } from '@cloudscape-design/components';
import { defineMessages, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import { fetchSharedAuthSession } from '../../api/auth-session';
import { getErrorMessage } from '../../utils/errorUtils';
import { UiError } from '../../hooks/utils/graphql-error';

import useInstalledFeatures from '../../hooks/use-installed-features';
import useCatalogFeatures from '../../hooks/use-catalog-features';
import useFeatureEntitlement from '../../hooks/use-feature-entitlement';
import useFeatureLaunchUrl from '../../hooks/use-feature-launch-url';
import useSubscribeFeature from '../../hooks/use-subscribe-feature';
import useUnsubscribeFeature from '../../hooks/use-unsubscribe-feature';
import { DEFAULT_LOCALE } from '../../i18n/locales';
import { useOptionalLocale } from '../../i18n/LocaleProvider';
import type { ExtensionTerraformAction, FeatureHostContext, FeatureLaunchUrl } from '../../types/feature-platform';
// Region this stack runs in — used only to name the Region in the
// "not available in <region>" message. The server-side catalog resolver is
// authoritative about availability; this is display text.
import { awsRegion } from '../../aws-exports';
import { FEATURES_PATH_PREFIX } from '../../routes/constants';

import FeatureLoader from './FeatureLoader';
import FeatureCatalogBrowser from './FeatureCatalogBrowser';
import LandingUpdateNotice from './LandingUpdateNotice';
import ExtensionTerraformModal, { UninstallExtensionButton } from './ExtensionTerraformModal';
import ExtensionCloudFormationModal, { type ExtensionCloudFormationAction } from './ExtensionCloudFormationModal';
import { resolveFeatureDocsUrl } from './feature-docs-url';
import { extensionDisplayName } from './catalog-translations';
import { availableRegionsOf, installedHasUpdate, notInstalledViewOf, pageOffersUpdate } from './install-offer';
import {
  isUnverifiedGrant,
  isVerifiedEntitlement,
  licenseModeMismatchNote,
  toEntitlementSource,
  unverifiedReason,
} from './entitlement-source';
import {
  ActiveSubscriptionBanner,
  AwaitingAdminInstall,
  ExpiredBanner,
  InstallPrompt,
  LearnMore,
  LoadingBlock,
  NotAvailableInRegion,
  SubscriptionRequired,
  UnverifiedSubscriptionBanner,
  UpToDateBanner,
  UpdateAvailableBanner,
} from './FeatureStateMessages';
import { catalogSourceIs, deploymentToolIs, entitlementSourceIs } from '../../types/feature-platform';

export interface FeaturePageProps {
  /**
   * Override the featureId from the URL. Useful for embedding FeaturePage in
   * other layouts or for tests. Defaults to `useParams().featureId`.
   */
  featureIdOverride?: string;
  /** Cognito groups of the current user (from useUserRole).  Empty = anonymous. */
  groups: string[];
  /** Name of the main IDP stack (passed to features via FeatureContext). */
  mainStackName: string;
  /**
   * Optional map of featureId -> marketplace listing URL. An OVERRIDE only —
   * the catalog entry's `marketplaceListingUrl` is the real source, so leaving
   * this unset is the normal case (no route passes it).
   */
  marketplaceUrls?: Record<string, string>;
  /**
   * The feature is the stack's landing page (`DefaultFeatureId`), shown
   * full-bleed: the version notice appears only when an update is available, as
   * one line, and the subscription notices only to Admins. Everything else, the
   * not-installed and expired states included, is as for any other feature.
   */
  landing?: boolean;
}

const messages = defineMessages<{ noIdToken: NoMessageValues }>({
  noIdToken: {
    id: 'featurePage.noIdToken',
    defaultMessage: 'No Cognito idToken available',
    description:
      "Error an installed extension's page can show when it asked for the user's sign-in token and the browser holds none, as when the session has ended. Cognito is the Amazon sign-in service and idToken the name of the token; keep both as they are.",
  },
});

/** The extension shows the error's own text, so it is worded here, in the UI's language. */
async function getAuthToken(intl: IntlShape): Promise<string> {
  const session = await fetchSharedAuthSession();
  const jwt = session.tokens?.idToken?.toString();
  if (!jwt) throw new Error(intl.formatMessage(messages.noIdToken));
  return jwt;
}

/**
 * The 7-state FeaturePage renderer — implements the state machine documented
 * in subscription-features/feature-platform/ui-extensions/README.md.
 *
 * State table:
 *
 *   | Entitlement | Installed | Role    | UI                          |
 *   |-------------|-----------|---------|-----------------------------|
 *   | NONE        | any       | any     | SubscriptionRequired        |
 *   | ACTIVE      | no        | admin   | InstallPrompt               |
 *   | ACTIVE      | no        | non-adm | AwaitingAdminInstall        |
 *   | ACTIVE      | yes, =v   | any     | Feature UI + UpToDate       |
 *   | ACTIVE      | yes, <v   | admin   | Feature UI + UpdateAvailable|
 *   | ACTIVE      | yes, <v   | non-adm | Feature UI + UpdateAvailable (no btn) |
 *   | EXPIRED     | yes       | any     | Feature UI blurred + Renew  |
 */
const FeaturePage: React.FC<FeaturePageProps> = ({ featureIdOverride, groups, mainStackName, marketplaceUrls, landing = false }) => {
  const params = useParams<{ featureId?: string; '*'?: string }>();
  const featureId = featureIdOverride ?? params.featureId ?? '';
  // Everything below /features/<featureId>/ — the route is `:featureId/*` — so a
  // feature can be deep-linked (#/features/insurance-claims/claims/<caseId>).
  const subPath = (params['*'] ?? '').replace(/^\/+|\/+$/g, '');
  const routerNavigate = useNavigate();
  const isAdmin = groups.includes('Admin');

  const { loading: installedLoading, byId, refresh: refreshInstalled } = useInstalledFeatures();
  const { byId: catalogById } = useCatalogFeatures();
  const { entitlement, loading: entitlementLoading, refresh: refreshEntitlement } = useFeatureEntitlement(featureId);
  const { fetch: fetchLaunchUrl, loading: launchLoading, error: launchError } = useFeatureLaunchUrl();
  const { subscribe, loading: subscribing, error: subscribeError } = useSubscribeFeature();
  const { unsubscribe, loading: cancelling, error: cancelError } = useUnsubscribeFeature();
  const locale = useOptionalLocale()?.locale ?? DEFAULT_LOCALE;
  const intl = useIntl();
  // The action of the open Terraform dialog (a Terraform host only), or null.
  const [terraformAction, setTerraformAction] = useState<ExtensionTerraformAction | null>(null);
  // The open CloudFormation dialog (a CloudFormation host only): the action and
  // the launch URL it offers, or null.
  const [cloudFormationLaunch, setCloudFormationLaunch] = useState<{
    action: ExtensionCloudFormationAction;
    launch: FeatureLaunchUrl;
  } | null>(null);
  // Why this host cannot install the release, when the launch URL says so.
  const [launchUnavailable, setLaunchUnavailable] = useState<string | null>(null);

  const installed = useMemo(() => byId(featureId), [byId, featureId]);
  const catalogEntry = useMemo(() => catalogById(featureId), [catalogById, featureId]);
  // Resolve ONCE, with the catalog as the fallback. The prop-only form was
  // always undefined in production — no route passes `marketplaceUrls` — and
  // only two of the five call sites below had a `?? catalogEntry` fallback, so
  // the "View on AWS Marketplace" button never rendered in the NONE, EXPIRED or
  // not-installed states. On a `marketplace-live` extension, where the in-UI
  // Subscribe button is deliberately suppressed because it drives the simulator,
  // that left an admin who genuinely needed to subscribe with no button at all.
  const marketplaceUrl = marketplaceUrls?.[featureId] ?? catalogEntry?.marketplaceListingUrl ?? undefined;

  const navigateWithinFeature = useCallback(
    (nextSubPath: string, options?: { replace?: boolean }) => {
      const clean = String(nextSubPath ?? '').replace(/^\/+/, '');
      const base = `${FEATURES_PATH_PREFIX}/${encodeURIComponent(featureId)}`;
      routerNavigate(clean ? `${base}/${clean}` : base, { replace: options?.replace ?? false });
    },
    [routerNavigate, featureId],
  );

  // Install and Update open one dialog per host type. A Terraform host has no
  // stack to create (its launchUrl is empty and must not be opened): its dialog
  // shows the Terraform configuration, the command and, with the runner, a run in
  // this account. A CloudFormation host's dialog offers the console and, when the
  // host sends one, the command; the buttons say they open a dialog, so it always
  // opens one. Update is the same launch URL: the resolver keeps the stack name, so
  // the console performs an Update Stack.
  const openAction = useCallback(
    async (action: ExtensionCloudFormationAction) => {
      setLaunchUnavailable(null);
      try {
        const urlInfo = await fetchLaunchUrl(featureId);
        if (deploymentToolIs(urlInfo.deploymentTool, 'terraform')) {
          if (urlInfo.terraformUnavailable) {
            setLaunchUnavailable(urlInfo.terraformUnavailable);
            return;
          }
          setTerraformAction(action);
          return;
        }
        setCloudFormationLaunch({ action, launch: urlInfo });
      } catch {
        // error is surfaced via the hook's `error` state
      }
    },
    [fetchLaunchUrl, featureId],
  );
  const handleInstall = useCallback(() => void openAction('install'), [openAction]);
  const handleUpdate = useCallback(() => void openAction('update'), [openAction]);
  const closeCloudFormationModal = useCallback(() => setCloudFormationLaunch(null), []);

  // Uninstall is offered only for an extension Terraform installed: a
  // CloudFormation-installed extension is removed by deleting its stack in the
  // CloudFormation console, which this page does not offer.
  const handleUninstall = useCallback(() => setTerraformAction('uninstall'), []);
  const closeTerraformModal = useCallback(() => setTerraformAction(null), []);
  const handleTerraformRunSucceeded = useCallback(() => {
    void refreshInstalled();
  }, [refreshInstalled]);

  // Tracks whether we're waiting for the admin to return from the
  // Marketplace / simulator tab. When true, the next `window.focus` event
  // triggers a one-shot entitlement refresh so the UI transitions from
  // NONE → ACTIVE without the admin having to manually reload.
  const awaitingMarketplaceReturn = useRef(false);

  const handleSubscribe = useCallback(async () => {
    try {
      const currentUrl = typeof window !== 'undefined' ? window.location.href : undefined;
      const subResult = await subscribe(featureId, { returnUrl: currentUrl });
      if (subResult.marketplaceUrl) {
        // Real AWS Marketplace does not expose subscribe as a silent RPC — the
        // buyer is redirected to a Marketplace-hosted page to accept pricing,
        // EULA, and the AWS Customer Agreement. We do the same via the
        // simulator's /marketplace/* HTML buyer console, then refresh the
        // entitlement state when the admin returns to this tab.
        awaitingMarketplaceReturn.current = true;
        window.open(subResult.marketplaceUrl, '_blank', 'noopener,noreferrer');
      } else {
        // No redirect URL (shouldn't happen — hook throws otherwise). Fall
        // back to the old behaviour of just refreshing caches.
        await Promise.all([refreshEntitlement(), refreshInstalled()]);
      }
    } catch {
      // error surfaced via hook's `subscribeError`
    }
  }, [subscribe, featureId, refreshEntitlement, refreshInstalled]);

  // Refresh entitlement + installed state when the admin returns to this tab
  // after completing (or cancelling) the Marketplace / simulator flow.
  useEffect(() => {
    const onFocus = () => {
      if (!awaitingMarketplaceReturn.current) return;
      awaitingMarketplaceReturn.current = false;
      // Fire-and-forget — consumers don't await these.
      void Promise.all([refreshEntitlement(), refreshInstalled()]);
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [refreshEntitlement, refreshInstalled]);

  const handleCancel = useCallback(async () => {
    try {
      await unsubscribe(featureId);
      // Invalidate both caches so the UI transitions to EXPIRED.
      await Promise.all([refreshEntitlement(), refreshInstalled()]);
    } catch {
      // error surfaced via hook's `cancelError`
    }
  }, [unsubscribe, featureId, refreshEntitlement, refreshInstalled]);

  // The Terraform dialog is rendered beside whichever state the page is in, so
  // it stays open while the installed list refreshes after a run (the page shows
  // its loading state meanwhile) and after an uninstall moves the page to the
  // not-installed state.
  const terraformModal = terraformAction ? (
    <ExtensionTerraformModal
      featureId={featureId}
      featureDisplayName={extensionDisplayName(installed, catalogEntry, featureId)}
      action={terraformAction}
      onDismiss={closeTerraformModal}
      onSucceeded={handleTerraformRunSucceeded}
    />
  ) : null;
  const cloudFormationModal = cloudFormationLaunch ? (
    <ExtensionCloudFormationModal
      featureDisplayName={extensionDisplayName(installed, catalogEntry, featureId)}
      action={cloudFormationLaunch.action}
      launch={cloudFormationLaunch.launch}
      onDismiss={closeCloudFormationModal}
    />
  ) : null;
  const withModal = (node: React.ReactNode): React.JSX.Element => (
    <>
      {node}
      {terraformModal}
      {cloudFormationModal}
    </>
  );
  // On a Terraform host, why this release cannot be installed there: from the
  // catalog before anything is clicked, or from the launch URL afterwards.
  const terraformUnavailable = catalogEntry?.terraformUnavailable ?? launchUnavailable;

  if (!featureId) {
    // /features with no id: the catalog browser — the discovery surface for
    // available (not-yet-installed) extensions, which don't get nav links.
    return <FeatureCatalogBrowser />;
  }
  if (installedLoading || entitlementLoading) {
    return withModal(<LoadingBlock />);
  }

  const state = entitlement?.state ?? 'NONE';
  // A translated catalog name first (the name an installed extension registered
  // is its English one), then installed.displayName (what the feature's own
  // RegisterFeature custom resource wrote when it deployed), then the catalog's
  // English name, then the raw featureId so the page still renders.
  const featureDisplayName = extensionDisplayName(installed, catalogEntry, featureId);
  // OSS features have no AWS Marketplace contract — drive the subscription
  // wording off the catalog `source` (auto-subscribe mode also reports
  // source='auto', covered separately for the installed banner). When the
  // catalog entry is missing we fall back to NOT treating it as OSS so the
  // marketplace-safe wording is the default.
  const isOss = catalogSourceIs(catalogEntry?.source, 'oss');
  const featureDescription = catalogEntry?.description ?? null;
  // "Learn more" link: docs-site slug/URL from the catalog, else the
  // marketplace listing. Null when neither is available.
  const docsUrl = resolveFeatureDocsUrl(catalogEntry);

  // --- Region-unavailable -------------------------------------------------
  // Checked BEFORE the entitlement states: if the extension isn't published for
  // this Region, a Subscribe button would dead-end, because even a valid
  // subscription can't be installed here. An already-installed feature is
  // exempt — it demonstrably works, whatever the catalog now says.
  // Which not-installed view applies, decided in one place so the side
  // navigation's Install badge (feature-platform-nav-items.ts) agrees with it.
  const notInstalledView = notInstalledViewOf({ installed: !!installed, catalogEntry, entitlementState: state, isAdmin });
  if (notInstalledView === 'not-in-region') {
    return withModal(
      <NotAvailableInRegion
        featureDisplayName={featureDisplayName}
        description={featureDescription}
        docsUrl={docsUrl}
        availableRegions={availableRegionsOf(catalogEntry)}
        currentRegion={awsRegion}
        marketplaceUrl={marketplaceUrl}
      />,
    );
  }

  // --- NONE ---------------------------------------------------------------
  if (state === 'NONE') {
    return withModal(
      <SubscriptionRequired
        featureDisplayName={featureDisplayName}
        description={featureDescription}
        docsUrl={docsUrl}
        marketplaceUrl={marketplaceUrl}
        canSubscribe={isAdmin}
        licenseMode={entitlement?.licenseMode}
        onSubscribe={isAdmin ? handleSubscribe : undefined}
        subscribing={subscribing}
        subscribeError={subscribeError ? getErrorMessage(subscribeError, intl) : null}
      />,
    );
  }

  // Paid extension being served without a confirmed subscription — `auto`
  // (checks off), `advisory` (check unreachable) or `simulated` (aimed at a
  // simulator). Only for marketplace features: an OSS extension has no
  // subscription to verify, so warning about it would be noise.
  //
  // Computed here rather than in the installed-only block below because the
  // not-yet-installed screens make the same claim ("Your subscription is
  // active") and were making it just as wrongly.
  const unverifiedGrant = !isOss && isUnverifiedGrant(state, entitlement?.source);

  // --- ACTIVE + not installed ---------------------------------------------
  if (notInstalledView === 'install-prompt' || notInstalledView === 'awaiting-admin') {
    return withModal(
      notInstalledView === 'install-prompt' ? (
        <InstallPrompt
          featureDisplayName={featureDisplayName}
          description={featureDescription}
          docsUrl={docsUrl}
          isOss={isOss}
          unverified={unverifiedGrant}
          loading={launchLoading}
          onInstall={handleInstall}
          // Matched against the server's English (TerraformUnavailableReason), so passed as sent; an error the UI raised is worded.
          errorMessage={launchError ? (launchError instanceof UiError ? launchError.wordedWith(intl) : launchError.message) : null}
          installTool={catalogEntry?.installTool}
          terraformUnavailable={terraformUnavailable}
        />
      ) : (
        <AwaitingAdminInstall featureDisplayName={featureDisplayName} docsUrl={docsUrl} isOss={isOss} unverified={unverifiedGrant} />
      ),
    );
  }

  // From this point on, `installed` is non-null.
  if (!installed) {
    // Safety: EXPIRED + not installed falls here. Treat as NONE.
    return withModal(
      <SubscriptionRequired
        featureDisplayName={featureDisplayName}
        marketplaceUrl={marketplaceUrl}
        canSubscribe={isAdmin}
        onSubscribe={isAdmin ? handleSubscribe : undefined}
        subscribing={subscribing}
        subscribeError={subscribeError ? getErrorMessage(subscribeError, intl) : null}
      />,
    );
  }

  // Narrowed to the documented vocabulary: an unknown wire value reaches the
  // extension as `none`, not as a source it was never told about.
  const entitlementSource = toEntitlementSource(entitlement?.source);
  const context: FeatureHostContext = {
    featureId,
    installedVersion: installed.installedVersion,
    featureApiEndpoint: installed.featureApiEndpoint ?? null,
    getAuthToken: () => getAuthToken(intl),
    mainStackName,
    uiAccessAllowed: state === 'ACTIVE',
    entitlementSource,
    // ACTIVE *and* actually checked against a Marketplace API. `auto` means
    // checks are switched off; `advisory` means the check was unreachable and we
    // allowed rather than locking out a possibly-paying customer. Neither is a
    // verified subscription, and collapsing them into `uiAccessAllowed: true`
    // is what makes that flag unusable as a licence gate.
    entitlementVerified: isVerifiedEntitlement(state, entitlementSource),
    locale,
    subPath,
    navigate: navigateWithinFeature,
  };

  const featureContent = (
    <FeatureLoader
      // Keyed so another feature gets a fresh loader: the loader's registration
      // state and its claim on the tools panel belong to one feature.
      key={featureId}
      featureId={featureId}
      uiBundlePath={installed.uiBundlePath}
      expectedVersion={installed.installedVersion}
      context={context}
    />
  );

  // Admin-only (the server refuses anyone else), only for an extension that
  // Terraform installed, and only on a host that installs with Terraform: a
  // CloudFormation host serves no Terraform dialog, so the button would dead-end.
  const canUninstall =
    isAdmin && deploymentToolIs(installed.deployer, 'terraform') && deploymentToolIs(catalogEntry?.installTool, 'terraform');

  // --- EXPIRED + installed ------------------------------------------------
  if (state === 'EXPIRED') {
    return withModal(
      <SpaceBetween size="l">
        <ExpiredBanner featureDisplayName={featureDisplayName} marketplaceUrl={marketplaceUrl} />
        {/* Dimmed wrapper — pointer-events:none makes the read-only nature obvious. */}
        <div aria-disabled="true" style={{ opacity: 0.55, pointerEvents: 'none', filter: 'grayscale(0.3)' }}>
          {featureContent}
        </div>
        {canUninstall && <UninstallExtensionButton onClick={handleUninstall} />}
      </SpaceBetween>,
    );
  }

  // Cancelling goes through `unsubscribeFeature`, which drives the simulator's
  // admin API. A REAL AWS Marketplace subscription can only be cancelled in the
  // buyer's Marketplace console, so don't offer a button that would fail — and
  // never offer it for an `advisory` state, where we never confirmed a
  // subscription in the first place.
  // `simulated` covers both seller-side modes (bundled simulator and
  // admin-supplied endpoint) — they were separate source values, and both are
  // cancellable through the simulator's admin API.
  const canCancelSubscription = isAdmin && entitlementSourceIs(entitlement?.source, 'simulated');

  // --- ACTIVE + installed --------------------------------------------------
  // Trust the server's `updateAvailable`, which compares SemVer properly and
  // only reports an update when latest is strictly NEWER. Recomputing it here
  // as `latest !== installed` resurrected the downgrade prompt that the
  // resolver already fixed: a feature installed with `--from-code` can be
  // AHEAD of the published latest, and plain inequality then invited the admin
  // to "update" backwards.
  const hasUpdate = installedHasUpdate(installed);
  // Whether the notice carries the Update button. Decided in one place so the side
  // navigation's Update badge (feature-platform-nav-items.ts) agrees with it.
  const offersUpdate = pageOffersUpdate({ installed, entitlementState: state, isAdmin, terraformUnavailable });
  // The landing feature is a business user's home page: the subscription notices
  // are for the Admins who can act on them, and the version notice is a single
  // line that appears only when there is an update.
  const showSubscriptionNotice = !landing || isAdmin;

  return withModal(
    <SpaceBetween size="l">
      {/* EXACTLY ONE subscription banner. These two used to render together, so
          an advisory grant produced a yellow "Subscription not verified"
          immediately above a green "Subscription active · Source: advisory" —
          the page contradicting itself, and making the extension's own honest
          "no subscription found" panel look like a third opinion.

          Unverified wins, because it is the true statement of the pair, and it
          carries the Cancel action so the simulator dev loop keeps its off
          switch. `ActiveSubscriptionBanner` now renders only when the
          subscription really was confirmed. Excluded from both:
            - `oss` — an open-source extension has no subscription at all;
              check_feature_entitlement short-circuits it to ACTIVE. Showing
              "Subscription active / Source: oss" with a Cancel button offered
              admins an action that cannot work.
            - `auto` — checks are switched off, so there is no contract to cancel
              (and `auto` is an unverified source, so it lands on the banner
              above). */}
      {!showSubscriptionNotice ? null : unverifiedGrant ? (
        <UnverifiedSubscriptionBanner
          featureDisplayName={featureDisplayName}
          // The banner shows the reported source verbatim, an undocumented one
          // included; only the extension's context is narrowed.
          source={entitlement?.source ?? 'none'}
          reason={unverifiedReason(entitlement?.source, intl)}
          // Appended to the existing banner rather than added as another one —
          // the contradictory-banner stack is what the previous change removed.
          mismatchNote={licenseModeMismatchNote(entitlement, intl)}
          marketplaceUrl={marketplaceUrl}
          canCancel={canCancelSubscription}
          onCancel={canCancelSubscription ? handleCancel : undefined}
          cancelling={cancelling}
          cancelError={cancelError ? getErrorMessage(cancelError, intl) : null}
        />
      ) : (
        entitlement &&
        !isOss &&
        !entitlementSourceIs(entitlement.source, 'auto') && (
          <ActiveSubscriptionBanner
            entitlement={entitlement}
            mismatchNote={licenseModeMismatchNote(entitlement, intl)}
            canCancel={canCancelSubscription}
            onCancel={canCancelSubscription ? handleCancel : undefined}
            cancelling={cancelling}
            cancelError={cancelError ? getErrorMessage(cancelError, intl) : null}
          />
        )
      )}
      {landing ? (
        hasUpdate && (
          <LandingUpdateNotice
            latestVersion={installed.latestVersion as string}
            onUpdate={offersUpdate ? handleUpdate : undefined}
            loading={launchLoading}
            installTool={catalogEntry?.installTool}
          />
        )
      ) : hasUpdate ? (
        <UpdateAvailableBanner
          installedVersion={installed.installedVersion}
          latestVersion={installed.latestVersion as string}
          isAdmin={isAdmin}
          onUpdate={offersUpdate ? handleUpdate : undefined}
          loading={launchLoading}
          installTool={catalogEntry?.installTool}
          terraformUnavailable={isAdmin ? terraformUnavailable : null}
        />
      ) : (
        // Version only — the subscription is stated once, by the banner above.
        <UpToDateBanner version={installed.installedVersion} />
      )}
      <LearnMore docsUrl={docsUrl} />
      {canUninstall && <UninstallExtensionButton onClick={handleUninstall} />}
      {featureContent}
    </SpaceBetween>,
  );
};

export default FeaturePage;
