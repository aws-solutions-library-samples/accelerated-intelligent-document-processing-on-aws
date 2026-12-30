// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React from 'react';
import { Alert, Box, Button, Container, Header, Link, SpaceBetween, Spinner } from '@cloudscape-design/components';

import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';

import type { FeatureEntitlement } from '../../types/feature-platform';
import { sourceDisplayLabel } from './entitlement-source';
import { formatDateTime, useFormatters } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';
import { deploymentToolIs, licenseModeIs } from '../../types/feature-platform';
import { describeServerText } from '../../hooks/utils/graphql-error';

type Bold = { readonly b: MessageTag };
type Named = { readonly b: MessageTag; readonly name: string };

/** Renders a `<b>...</b>` element value: the extension's name, a button or a setting named inside a sentence. */
const bold = (chunks: React.ReactNode[]): React.JSX.Element => <b>{chunks}</b>;

/** The text of the page an extension shows before and around its own user interface. */
const messages = defineMessages<{
  manageSubscription: NoMessageValues;
  learnMore: NoMessageValues;
  opensInNewTab: NoMessageValues;
  warningIcon: NoMessageValues;
  infoIcon: NoMessageValues;
  notInRegionHeader: NoMessageValues;
  notInRegionNamed: Named & { readonly region: string };
  notInRegionUnnamed: Named;
  installableIn: Bold & { readonly regions: string };
  noRegions: NoMessageValues;
  viewOnMarketplace: NoMessageValues;
  subscriptionRequiredDescription: NoMessageValues;
  subscriptionRequiredHeader: NoMessageValues;
  noSubscriptionYet: Named;
  subscribeHint: Bold;
  listingHint: Bold;
  noListingUrl: Named;
  afterSubscribing: NoMessageValues;
  subscribeError: NoMessageValues;
  subscribe: NoMessageValues;
  installDescriptionOss: NoMessageValues;
  installDescriptionUnverified: NoMessageValues;
  installDescriptionActive: NoMessageValues;
  readyToInstall: NoMessageValues;
  subscriptionNotVerified: NoMessageValues;
  subscriptionActive: NoMessageValues;
  installBodyOss: Named;
  installBodyUnverified: Named;
  installBodyActive: Named;
  launchError: NoMessageValues;
  notInstalledDescription: NoMessageValues;
  awaitingHeader: NoMessageValues;
  awaitingBodyOss: Named;
  awaitingBodyUnverified: Named;
  awaitingBodyActive: Named;
  upToDate: { readonly version: string };
  upToDateIcon: NoMessageValues;
  updateHeader: { readonly version: string };
  updateButton: NoMessageValues;
  updateBody: Bold & { readonly installed: string; readonly latest: string };
  askAdminToUpdate: NoMessageValues;
  expiredHeader: NoMessageValues;
  renew: NoMessageValues;
  expiredBody: Named;
  unverifiedHeader: { readonly source: string };
  unverifiedBody: Named;
  viewSubscriptionOnMarketplace: NoMessageValues;
  cancelSubscription: NoMessageValues;
  cancelError: NoMessageValues;
  activeHeader: { readonly source: string };
  activeHeaderExpires: { readonly source: string; readonly expires: string };
  activeIcon: NoMessageValues;
  checkingSubscription: NoMessageValues;
}>({
  manageSubscription: {
    id: 'featurePage.state.manageSubscription',
    defaultMessage: 'Manage subscription',
    description:
      "Button in the subscription banners of a paid extension's page that opens the user's AWS Marketplace subscriptions console in a new tab.",
  },
  learnMore: {
    id: 'featurePage.state.learnMore',
    defaultMessage: 'Learn more',
    description: "Link on an extension's page to the extension's documentation, opened in a new tab.",
  },
  opensInNewTab: {
    id: 'featurePage.state.opensInNewTab',
    defaultMessage: 'Opens in a new tab',
    description: "Screen-reader label of the external-link icon beside the Learn more link on an extension's page.",
  },
  warningIcon: {
    id: 'featurePage.state.warningIcon',
    defaultMessage: 'Warning',
    description: "Screen-reader label of the warning icon of a banner on an extension's page.",
  },
  infoIcon: {
    id: 'featurePage.state.infoIcon',
    defaultMessage: 'Info',
    description: "Screen-reader label of the information icon of a banner on an extension's page.",
  },
  notInRegionHeader: {
    id: 'featurePage.state.notInRegionHeader',
    defaultMessage: 'Not available in this Region',
    description: "Header of the banner on an extension's page when the extension is not published for the AWS Region of this deployment.",
  },
  notInRegionNamed: {
    id: 'featurePage.state.notInRegionNamed',
    defaultMessage: "<b>{name}</b> isn't available in {region}.",
    description:
      'First sentence of the Not available in this Region banner. {name} is the extension name, {region} the AWS Region code of this deployment, such as eu-west-1.',
  },
  notInRegionUnnamed: {
    id: 'featurePage.state.notInRegionUnnamed',
    defaultMessage: "<b>{name}</b> isn't available in this Region.",
    description: 'First sentence of the Not available in this Region banner when the Region is not known. {name} is the extension name.',
  },
  installableIn: {
    id: 'featurePage.state.installableIn',
    defaultMessage: 'It can be installed in <b>{regions}</b>. To use it, deploy the IDP Accelerator in one of those Regions.',
    description:
      'Second sentence of the Not available in this Region banner. {regions} is a comma-separated list of AWS Region codes. IDP Accelerator is the product name.',
  },
  noRegions: {
    id: 'featurePage.state.noRegions',
    defaultMessage: 'No Regions are currently published for this extension.',
    description: 'Second sentence of the Not available in this Region banner when the extension is published for no Region.',
  },
  viewOnMarketplace: {
    id: 'featurePage.state.viewOnMarketplace',
    defaultMessage: 'View on AWS Marketplace',
    description: "Button on an extension's page that opens the extension's AWS Marketplace listing in a new tab.",
  },
  subscriptionRequiredDescription: {
    id: 'featurePage.state.subscriptionRequiredDescription',
    defaultMessage: 'This feature requires an active AWS Marketplace subscription.',
    description:
      'Description under the name of a paid extension on its page when there is no subscription and the catalog gives no description.',
  },
  subscriptionRequiredHeader: {
    id: 'featurePage.state.subscriptionRequiredHeader',
    defaultMessage: 'Subscription required',
    description: "Header of the banner on a paid extension's page when the user's account has no active subscription for it.",
  },
  noSubscriptionYet: {
    id: 'featurePage.state.noSubscriptionYet',
    defaultMessage: "You don't have an active subscription for <b>{name}</b> yet.",
    description: 'First sentence of the Subscription required banner. {name} is the extension name.',
  },
  subscribeHint: {
    id: 'featurePage.state.subscribeHint',
    defaultMessage:
      'Click <b>Subscribe</b> to open the AWS Marketplace listing in a new tab, where you accept pricing, the seller EULA, and the AWS Customer Agreement.',
    description:
      'Sentence of the Subscription required banner, for an Admin who is offered the Subscribe button. <b>Subscribe</b> names that button. EULA is the end user licence agreement; AWS Customer Agreement is the name of a document.',
  },
  listingHint: {
    id: 'featurePage.state.listingHint',
    defaultMessage:
      'Click <b>View on AWS Marketplace</b> to accept pricing, the seller EULA, and the AWS Customer Agreement. A real AWS Marketplace subscription can only be created there.',
    description:
      'Sentences of the Subscription required banner when only the listing link is offered. <b>View on AWS Marketplace</b> names that button. EULA is the end user licence agreement; AWS Customer Agreement is the name of a document.',
  },
  noListingUrl: {
    id: 'featurePage.state.noListingUrl',
    defaultMessage:
      'This stack has no AWS Marketplace listing URL registered for <b>{name}</b>, so there is no link to offer here. Add <b>marketplaceListingUrl</b> to its entry in <b>config_library/extensions-marketplace.yaml</b> and republish.',
    description:
      'Sentences of the Subscription required banner when there is no way to subscribe from this page. {name} is the extension name; marketplaceListingUrl is a field name and config_library/extensions-marketplace.yaml a file path, both kept as written.',
  },
  afterSubscribing: {
    id: 'featurePage.state.afterSubscribing',
    defaultMessage: 'Once the subscription is active, an admin can install the extension into this IDP stack.',
    description: 'Last sentence of the Subscription required banner.',
  },
  subscribeError: {
    id: 'featurePage.state.subscribeError',
    defaultMessage: 'Failed to subscribe',
    description: "Header of the error shown on a paid extension's page when the Subscribe request failed. The server message follows.",
  },
  subscribe: {
    id: 'featurePage.state.subscribe',
    defaultMessage: 'Subscribe',
    description: "Primary button, for an Admin, on a paid extension's page that opens the AWS Marketplace listing to subscribe.",
  },
  installDescriptionOss: {
    id: 'featurePage.state.installDescriptionOss',
    defaultMessage: 'Install this extension to add it to your IDP stack.',
    description: 'Description under the name of an open-source extension that is not installed, on its page, when the catalog gives none.',
  },
  installDescriptionUnverified: {
    id: 'featurePage.state.installDescriptionUnverified',
    defaultMessage: 'Your subscription could not be confirmed. You can still install the feature stack.',
    description:
      "Description under the name of a paid extension that is not installed, on its page, when the subscription could not be confirmed and the catalog gives no description. The feature stack is the extension's CloudFormation stack.",
  },
  installDescriptionActive: {
    id: 'featurePage.state.installDescriptionActive',
    defaultMessage: 'Your subscription is active. Install the feature stack to unlock it.',
    description:
      "Description under the name of a paid extension that is not installed, on its page, when the subscription is active and the catalog gives no description. The feature stack is the extension's CloudFormation stack.",
  },
  readyToInstall: {
    id: 'featurePage.state.readyToInstall',
    defaultMessage: 'Ready to install',
    description: "Header of the banner on an open-source extension's page, for an Admin, when the extension is not installed yet.",
  },
  subscriptionNotVerified: {
    id: 'featurePage.state.subscriptionNotVerified',
    defaultMessage: 'Subscription not verified',
    description:
      "Header of the banner on a paid extension's page, for an Admin, when it is not installed and the host allows installing it without a confirmed subscription.",
  },
  subscriptionActive: {
    id: 'featurePage.state.subscriptionActive',
    defaultMessage: 'Subscription active',
    description: "Header of the banner on a paid extension's page, for an Admin, when it is not installed and the subscription is active.",
  },
  installBodyOss: {
    id: 'featurePage.state.installBodyOss',
    defaultMessage: '<b>{name}</b> is available to install. Install the feature stack into this account to start using it.',
    description:
      "Body of the Ready to install banner. {name} is the extension name; the feature stack is the extension's CloudFormation stack.",
  },
  installBodyUnverified: {
    id: 'featurePage.state.installBodyUnverified',
    defaultMessage:
      'The host could not confirm an AWS Marketplace subscription for <b>{name}</b>, and is allowing installation anyway. The extension performs its own subscription check at runtime, so it may still refuse to work until you subscribe.',
    description: 'Body of the Subscription not verified banner on a paid extension that is not installed. {name} is the extension name.',
  },
  installBodyActive: {
    id: 'featurePage.state.installBodyActive',
    defaultMessage:
      'Your AWS Marketplace subscription for <b>{name}</b> is active. Install the feature stack into this account to start using it.',
    description:
      "Body of the Subscription active banner on a paid extension that is not installed. {name} is the extension name; the feature stack is the extension's CloudFormation stack.",
  },
  launchError: {
    id: 'featurePage.state.launchError',
    defaultMessage: 'Failed to build launch URL',
    description:
      'Header of the error shown under the Install button on a CloudFormation host when the server could not prepare the CloudFormation console link. The server message follows.',
  },
  notInstalledDescription: {
    id: 'featurePage.state.notInstalledDescription',
    defaultMessage: 'This feature has not been installed yet.',
    description: 'Description under the name of an extension on its page, for a user who is not an Admin, when it is not installed.',
  },
  awaitingHeader: {
    id: 'featurePage.state.awaitingHeader',
    defaultMessage: 'Awaiting installation',
    description: "Header of the banner on an extension's page, for a user who is not an Admin, when it is not installed yet.",
  },
  awaitingBodyOss: {
    id: 'featurePage.state.awaitingBodyOss',
    defaultMessage:
      '<b>{name}</b> is available but has not been installed into this IDP stack yet. Ask an IDP administrator to install it.',
    description: 'Body of the Awaiting installation banner for an open-source extension. {name} is the extension name.',
  },
  awaitingBodyUnverified: {
    id: 'featurePage.state.awaitingBodyUnverified',
    defaultMessage:
      '<b>{name}</b> has not been installed into this IDP stack yet, and the host could not confirm an AWS Marketplace subscription for it. Ask an IDP administrator to install it.',
    description:
      'Body of the Awaiting installation banner for a paid extension whose subscription could not be confirmed. {name} is the extension name.',
  },
  awaitingBodyActive: {
    id: 'featurePage.state.awaitingBodyActive',
    defaultMessage:
      'Your AWS Marketplace subscription for <b>{name}</b> is active, but the feature stack has not been installed into this IDP stack yet. Ask an IDP administrator to install it.',
    description:
      "Body of the Awaiting installation banner for a paid extension whose subscription is active. {name} is the extension name; the feature stack is the extension's CloudFormation stack.",
  },
  upToDate: {
    id: 'featurePage.state.upToDate',
    defaultMessage: 'v{version} — up to date',
    description: "Banner on an installed extension's page when it runs the latest version. {version} is a version number such as 1.2.0.",
  },
  upToDateIcon: {
    id: 'featurePage.state.upToDateIcon',
    defaultMessage: 'Active',
    description: 'Screen-reader label of the success icon of the up-to-date banner on an installed extension page.',
  },
  updateHeader: {
    id: 'featurePage.state.updateHeader',
    defaultMessage: 'Update available: v{version}',
    description:
      "Header of the banner on an installed extension's page when a newer version is published. {version} is that version number.",
  },
  updateButton: {
    id: 'featurePage.state.updateButton',
    defaultMessage: 'Update',
    description:
      'Button, for an Admin, in the Update available banner on a CloudFormation host: opens the dialog that updates the extension.',
  },
  updateBody: {
    id: 'featurePage.state.updateBody',
    defaultMessage: 'You are running <b>v{installed}</b>. Version <b>v{latest}</b> is available.',
    description: 'Body of the Update available banner. {installed} is the installed version number and {latest} the newer one.',
  },
  askAdminToUpdate: {
    id: 'featurePage.state.askAdminToUpdate',
    defaultMessage: 'Ask your admin to install the update.',
    description: 'Sentence after the body of the Update available banner, for a user who is not an Admin.',
  },
  expiredHeader: {
    id: 'featurePage.state.expiredHeader',
    defaultMessage: 'Subscription expired',
    description: "Header of the banner on an installed paid extension's page when its subscription has expired.",
  },
  renew: {
    id: 'featurePage.state.renew',
    defaultMessage: 'Renew',
    description: "Button in the Subscription expired banner that opens the extension's AWS Marketplace listing in a new tab.",
  },
  expiredBody: {
    id: 'featurePage.state.expiredBody',
    defaultMessage:
      'Your AWS Marketplace subscription for <b>{name}</b> has expired. The feature is shown in read-only mode. Renew on AWS Marketplace to restore full access.',
    description: 'Body of the Subscription expired banner. {name} is the extension name.',
  },
  unverifiedHeader: {
    id: 'featurePage.state.unverifiedHeader',
    defaultMessage: 'Access allowed without a verified subscription · source: {source}',
    description:
      "Header of the warning banner on an installed paid extension's page when access is allowed without a confirmed subscription. {source} is an identifier of the check, such as auto, advisory or simulated, kept as written.",
  },
  unverifiedBody: {
    id: 'featurePage.state.unverifiedBody',
    defaultMessage: 'Access to <b>{name}</b> is being allowed without a confirmed AWS Marketplace subscription.',
    description: 'First sentence of the unverified-subscription warning banner; the reason follows. {name} is the extension name.',
  },
  viewSubscriptionOnMarketplace: {
    id: 'featurePage.state.viewSubscriptionOnMarketplace',
    defaultMessage: 'View subscription on AWS Marketplace',
    description: "Button in the unverified-subscription warning banner that opens the extension's AWS Marketplace listing in a new tab.",
  },
  cancelSubscription: {
    id: 'featurePage.state.cancelSubscription',
    defaultMessage: 'Cancel Subscription',
    description: 'Button, for an Admin, in the subscription banner of a simulator-backed subscription, that cancels it.',
  },
  cancelError: {
    id: 'featurePage.state.cancelError',
    defaultMessage: 'Failed to cancel subscription',
    description:
      'Header of the error shown in the subscription banner when cancelling the subscription failed. The server message follows.',
  },
  activeHeader: {
    id: 'featurePage.state.activeHeader',
    defaultMessage: 'Subscription active ({source})',
    description:
      "Header of the banner on an installed paid extension's page when its subscription was confirmed. {source} names who confirmed it, such as AWS Marketplace.",
  },
  activeHeaderExpires: {
    id: 'featurePage.state.activeHeaderExpires',
    defaultMessage: 'Subscription active ({source}) · expires {expires}',
    description:
      'Header of the confirmed-subscription banner when the subscription has an end date. {source} names who confirmed it, such as AWS Marketplace; {expires} is a formatted date and time.',
  },
  activeIcon: {
    id: 'featurePage.state.activeIcon',
    defaultMessage: 'Subscription active',
    description: 'Screen-reader label of the success icon of the confirmed-subscription banner.',
  },
  checkingSubscription: {
    id: 'featurePage.state.checkingSubscription',
    defaultMessage: 'Checking subscription…',
    description: "Text under the spinner while an extension's page reads whether the extension is installed and subscribed.",
  },
});

/**
 * The buyer's own AWS Marketplace subscription management console.
 *
 * Deliberately NOT the product listing page: a listing sells a subscription,
 * whereas "manage" means view the agreement, change the offer, or cancel — all of
 * which live in the buyer account's Marketplace console. A real AWS Marketplace
 * subscription cannot be cancelled from this UI at all (the in-UI Cancel button
 * drives the simulator's admin API), so this link is the only honest path to it.
 *
 * Region-free on purpose: AWS Marketplace is a us-east-1 service and the console
 * redirects there from wherever the buyer is signed in. Same URL the
 * "After subscribing on AWS Marketplace" doc page points at, so the two agree.
 */
export const MARKETPLACE_SUBSCRIPTIONS_CONSOLE_URL = 'https://console.aws.amazon.com/marketplace/home#/subscriptions';

/**
 * Link out to the buyer's AWS Marketplace subscriptions console.
 *
 * Rendered on every state that has established the extension is PAID and the
 * customer has (or may have) a subscription — active-and-installed,
 * active-but-not-installed, and awaiting-admin-install alike. A customer who has
 * paid needs the same one thing from all of them: somewhere to go and look at,
 * change, or cancel what they are paying for.
 *
 * Deliberately not gated on the IDP `Admin` group. Viewing and cancelling a
 * Marketplace subscription happens in the AWS console under the caller's own IAM
 * permissions — an IDP viewer may well be the account's billing owner, and the
 * link grants nothing by existing.
 *
 * NOT shown on the NONE state, which needs the *listing* (where a subscription
 * is created) rather than the management console.
 */
export const ManageSubscriptionButton: React.FC = () => (
  <Button iconName="external" href={MARKETPLACE_SUBSCRIPTIONS_CONSOLE_URL} target="_blank">
    <FormattedMessage {...messages.manageSubscription} />
  </Button>
);

/** "Learn more" external doc link, rendered when a docsUrl is available. */
export const LearnMore: React.FC<{ docsUrl?: string | null }> = ({ docsUrl }) => {
  const intl = useIntl();
  return docsUrl ? (
    <Box>
      <Link href={docsUrl} external externalIconAriaLabel={intl.formatMessage(messages.opensInNewTab)}>
        <FormattedMessage {...messages.learnMore} />
      </Link>
    </Box>
  ) : null;
};

/**
 * Region-unavailable state — the extension isn't published for this Region.
 *
 * Takes priority over `SubscriptionRequired`: offering Subscribe here would
 * dead-end, because even a valid subscription can't be installed. Marketplace
 * extensions are Region-scoped because `sam package` bakes an absolute,
 * Region-specific s3:// CodeUri into the published template, and a Lambda's code
 * bucket must live in the function's own Region.
 */
export const NotAvailableInRegion: React.FC<{
  featureDisplayName: string;
  description?: string | null;
  docsUrl?: string | null;
  /** Regions the extension IS published to. Empty when unknown. */
  availableRegions?: string[];
  /** Region this stack runs in, when the UI knows it. */
  currentRegion?: string | null;
  /** Public listing page, so the admin can still read about it. */
  marketplaceUrl?: string;
}> = ({ featureDisplayName, description, docsUrl, availableRegions, currentRegion, marketplaceUrl }) => {
  const intl = useIntl();
  return (
    <Container
      header={
        <Header variant="h1" description={description || undefined}>
          {featureDisplayName}
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Alert
          type="warning"
          header={<FormattedMessage {...messages.notInRegionHeader} />}
          statusIconAriaLabel={intl.formatMessage(messages.warningIcon)}
        >
          {currentRegion ? (
            <FormattedMessage {...messages.notInRegionNamed} values={{ b: bold, name: featureDisplayName, region: currentRegion }} />
          ) : (
            <FormattedMessage {...messages.notInRegionUnnamed} values={{ b: bold, name: featureDisplayName }} />
          )}{' '}
          {availableRegions && availableRegions.length > 0 ? (
            <FormattedMessage {...messages.installableIn} values={{ b: bold, regions: availableRegions.join(', ') }} />
          ) : (
            <FormattedMessage {...messages.noRegions} />
          )}
        </Alert>
        {marketplaceUrl && (
          <Box>
            <Button iconName="external" href={marketplaceUrl} target="_blank">
              <FormattedMessage {...messages.viewOnMarketplace} />
            </Button>
          </Box>
        )}
        <LearnMore docsUrl={docsUrl} />
      </SpaceBetween>
    </Container>
  );
};

/** NONE state — no entitlement (marketplace features only). Admin sees an in-UI Subscribe button. */
export const SubscriptionRequired: React.FC<{
  featureDisplayName: string;
  /** Short feature description shown under the title. */
  description?: string | null;
  /** "Learn more" doc link (docs-site or marketplace listing). */
  docsUrl?: string | null;
  marketplaceUrl?: string;
  /** Admin-only: if true, render the in-UI Subscribe button. Non-admins see the marketplace link only. */
  canSubscribe?: boolean;
  /**
   * The authority this extension is checked against. When it is
   * `marketplace-live` the in-UI Subscribe button is suppressed: that button
   * drives `subscribeFeature`, which on a simulator-configured stack redirects to
   * the simulator's buyer console — a subscription the extension will ignore,
   * because it only honours real AWS Marketplace. The listing link below is the
   * only real path, and a real subscription can only be created there anyway.
   * A schema `String`: compared against the `FeatureLicenseMode` values.
   */
  licenseMode?: string | null;
  /** Click handler for the in-UI Subscribe button (wired to useSubscribeFeature). */
  onSubscribe?: () => void;
  /** Loading indicator for the Subscribe button. */
  subscribing?: boolean;
  /** Error string from the last subscribe attempt (if any). */
  subscribeError?: string | null;
}> = ({
  featureDisplayName,
  description,
  docsUrl,
  marketplaceUrl,
  canSubscribe,
  licenseMode,
  onSubscribe,
  subscribing,
  subscribeError,
}) => {
  const intl = useIntl();
  const offerInUiSubscribe = canSubscribe && !!onSubscribe && !licenseModeIs(licenseMode, 'marketplace-live');
  return (
    <Container
      header={
        <Header variant="h1" description={description || intl.formatMessage(messages.subscriptionRequiredDescription)}>
          {featureDisplayName}
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Alert
          type="info"
          header={<FormattedMessage {...messages.subscriptionRequiredHeader} />}
          statusIconAriaLabel={intl.formatMessage(messages.infoIcon)}
        >
          <FormattedMessage {...messages.noSubscriptionYet} values={{ b: bold, name: featureDisplayName }} />{' '}
          {offerInUiSubscribe ? (
            <FormattedMessage {...messages.subscribeHint} values={{ b: bold }} />
          ) : marketplaceUrl ? (
            <FormattedMessage {...messages.listingHint} values={{ b: bold }} />
          ) : (
            // No in-UI Subscribe and no listing URL means there is no way forward
            // from this screen. Say so rather than rendering a bare alert with no
            // buttons and leaving the admin to guess — which is exactly what
            // happened while the listing URL wasn't being read from the catalog.
            <FormattedMessage {...messages.noListingUrl} values={{ b: bold, name: featureDisplayName }} />
          )}{' '}
          <FormattedMessage {...messages.afterSubscribing} />
        </Alert>
        {subscribeError && (
          <Alert type="error" header={<FormattedMessage {...messages.subscribeError} />}>
            {subscribeError}
          </Alert>
        )}
        <Box>
          <SpaceBetween direction="horizontal" size="s">
            {offerInUiSubscribe && (
              <Button variant="primary" iconName="external" loading={subscribing} onClick={onSubscribe}>
                <FormattedMessage {...messages.subscribe} />
              </Button>
            )}
            {marketplaceUrl && (
              <Button variant={offerInUiSubscribe ? 'normal' : 'primary'} iconName="external" href={marketplaceUrl} target="_blank">
                <FormattedMessage {...messages.viewOnMarketplace} />
              </Button>
            )}
          </SpaceBetween>
        </Box>
        <LearnMore docsUrl={docsUrl} />
      </SpaceBetween>
    </Container>
  );
};

/**
 * The Install and Update wording for a host that installs extensions with Terraform.
 * Only these go through react-intl: the CloudFormation wording around them is
 * untouched, so a CloudFormation host renders exactly what it did before.
 */
const terraformMessages = defineMessages<{
  install: NoMessageValues;
  installHelp: NoMessageValues;
  installError: NoMessageValues;
  update: NoMessageValues;
  unavailableHeader: NoMessageValues;
  cloudFormationInstall: NoMessageValues;
  cloudFormationInstallHelp: NoMessageValues;
  unavailableNoModule: { readonly featureId: string };
  unavailableNoPointer: { readonly featureId: string; readonly location: string };
  unavailableNoPointerUnlistable: { readonly featureId: string; readonly location: string };
}>({
  unavailableNoPointer: {
    id: 'featurePage.terraform.unavailableNoPointer',
    defaultMessage:
      '{featureId} is not yet available for Terraform deployments: its current release publishes no Terraform module (S3 answered that {location} does not exist). It can be installed here once a release of it is published with idp-feature-cli publish --terraform.',
    description:
      'Error in the extension Terraform dialog, on a host deployed with Terraform, when the extension release has no Terraform module in its own bucket. {featureId} is the extension ID, such as my-extension; {location} is the s3:// address of the module pointer that is missing; idp-feature-cli publish --terraform is a command, kept as written.',
  },
  unavailableNoPointerUnlistable: {
    id: 'featurePage.terraform.unavailableNoPointerUnlistable',
    defaultMessage:
      '{featureId} is not yet available for Terraform deployments: its current release publishes no Terraform module (S3 answered that {location} does not exist or cannot be read, which is what it answers for a missing object in a bucket the reader cannot list). It can be installed here once a release of it is published with idp-feature-cli publish --terraform.',
    description:
      "Error in the extension Terraform dialog, on a host deployed with Terraform, when the extension release has no Terraform module in its seller's bucket, which the host reads without being able to list it, so S3 cannot tell a missing object from a refused one. {featureId} is the extension ID; {location} is the s3:// address of the module pointer; idp-feature-cli publish --terraform is a command, kept as written.",
  },
  unavailableNoModule: {
    id: 'featurePage.terraform.unavailableNoModule',
    defaultMessage:
      "{featureId} is not yet available for Terraform deployments: its current release reads the host's CloudFormation exports, and publishes no Terraform module (its catalog entry does not list ssm in hostValueSources). It can be installed on this host once a release of it reads host values from Parameter Store.",
    description:
      'Body of the Not yet available for Terraform deployments notice, on a host deployed with Terraform. {featureId} is the extension ID, such as my-extension; ssm and hostValueSources are a value and a field name of the catalog, kept as written.',
  },
  unavailableHeader: {
    id: 'featurePage.terraform.unavailableHeader',
    defaultMessage: 'Not yet available for Terraform deployments',
    description:
      'Header of the notice on the page of an extension, on a host deployed with Terraform, when the extension release publishes no Terraform module, so it cannot be installed or updated here. The reason from the server follows.',
  },
  cloudFormationInstall: {
    id: 'featurePage.cloudformation.installButton',
    defaultMessage: 'Install',
    description:
      'Primary button on the page of an extension that is not installed yet, for Admin users, on a host deployed with CloudFormation: opens the dialog that installs it in the CloudFormation console or from a terminal.',
  },
  cloudFormationInstallHelp: {
    id: 'featurePage.cloudformation.installHelp',
    defaultMessage:
      'The button opens a dialog with the ways to install the extension as a CloudFormation stack: in the CloudFormation console, pre-filled with its template and parameters, and with a command from a terminal when this host provides one. The extension registers itself with this UI once its stack is deployed, typically within a few minutes.',
    description:
      'Help text under the Install button, on a host deployed with CloudFormation. The dialog always offers the console; it offers the command only when the host sends one.',
  },
  install: {
    id: 'featurePage.terraform.installButton',
    defaultMessage: 'Install with Terraform',
    description:
      'Primary button on the page of an extension that is not installed yet, for Admin users, on a host deployed with Terraform: opens the dialog with the Terraform configuration that installs it.',
  },
  installHelp: {
    id: 'featurePage.terraform.installHelp',
    defaultMessage:
      'The button shows the Terraform configuration that installs the extension, which you apply from your own pipeline. When this host runs Terraform itself, you can also start the installation from there. The extension registers itself with this UI once it is deployed.',
    description: 'Help text under the Install with Terraform button, on a host deployed with Terraform.',
  },
  installError: {
    id: 'featurePage.terraform.installError',
    defaultMessage: 'Could not prepare the installation',
    description:
      'Header of the error shown under the Install with Terraform button when the server could not prepare the installation. The server message follows.',
  },
  update: {
    id: 'featurePage.terraform.updateButton',
    defaultMessage: 'Update with Terraform',
    description:
      'Button on the update notice of an installed extension, for Admin users, on a host deployed with Terraform: opens the dialog with the Terraform configuration that updates it.',
  },
});

/**
 * The server's one reason a Terraform host cannot install a release, as
 * `terraform_unavailable_reason` in `lib/idp_sdk/idp_sdk/_core/extension_terraform_host.py`
 * (and its two copies in the `list_catalog_features` and `get_feature_launch_url`
 * resolvers) writes it. The server sends English text rather than a code, so the
 * known sentence is recognised here and rendered in the UI's language; any other
 * text is shown as the server sent it.
 */
const TERRAFORM_NO_MODULE_REASON =
  /^(\S+) is not yet available for Terraform deployments: its current release reads the host's CloudFormation exports, and publishes no Terraform module \(its catalog entry does not list ssm in hostValueSources\)\. It can be installed on this host once a release of it reads host values from Parameter Store\.$/;

/**
 * The server's other such reason: the release lists `ssm`, but its module pointer is not
 * in S3, as `load_verified_module` in the same SDK module writes it when the Terraform
 * dialog reads the configuration. The third group is present when the bucket is a seller's,
 * which the host reads unsigned and cannot list.
 */
const TERRAFORM_NO_POINTER_REASON =
  /^(\S+) is not yet available for Terraform deployments: its current release publishes no Terraform module \(S3 answered that (s3:\/\/\S+) does not exist( or cannot be read, which is what it answers for a missing object in a bucket the reader cannot list)?\)\. It can be installed here once a release of it is published with idp-feature-cli publish --terraform\.$/;

/**
 * The reason a Terraform host cannot install the release, in the UI's language when the
 * server sent one of the known sentences, and as the server sent it otherwise.
 */
export const TerraformUnavailableReason: React.FC<{ reason: string }> = ({ reason }) => {
  const intl = useIntl();
  const text = reason.trim();
  const noModule = TERRAFORM_NO_MODULE_REASON.exec(text);
  if (noModule) return <FormattedMessage {...terraformMessages.unavailableNoModule} values={{ featureId: noModule[1] }} />;
  const noPointer = TERRAFORM_NO_POINTER_REASON.exec(text);
  if (noPointer) {
    const message = noPointer[3] ? terraformMessages.unavailableNoPointerUnlistable : terraformMessages.unavailableNoPointer;
    return <FormattedMessage {...message} values={{ featureId: noPointer[1], location: noPointer[2] }} />;
  }
  // Any other text is the server's: its codes are worded in the UI's language, the rest is shown as sent.
  return <>{describeServerText(reason, intl)}</>;
};

/** Installable (not yet installed) — admin sees this.
 *
 * For OSS features there is no subscription concept, so the wording is purely
 * about installing. For marketplace features the wording follows whether the
 * subscription was actually verified — claiming "your subscription is active"
 * off the back of an `auto` / `advisory` / `simulated` grant is the same lie the
 * installed page used to tell, one screen earlier.
 */
export const InstallPrompt: React.FC<{
  featureDisplayName: string;
  description?: string | null;
  /** "Learn more" doc link. */
  docsUrl?: string | null;
  /** True for open-source features (no AWS Marketplace subscription). */
  isOss?: boolean;
  /** True when access is being allowed without a confirmed subscription. */
  unverified?: boolean;
  loading: boolean;
  onInstall: () => void;
  errorMessage: string | null;
  /**
   * How this host installs the extension (the catalog's `installTool`, one of the
   * `FeatureDeploymentTool` values); absent or unknown means CloudFormation.
   */
  installTool?: string | null;
  /** On a Terraform host: why this release cannot be installed there. No install is offered then. */
  terraformUnavailable?: string | null;
}> = ({
  featureDisplayName,
  description,
  docsUrl,
  isOss,
  unverified,
  loading,
  onInstall,
  errorMessage,
  installTool,
  terraformUnavailable,
}) => {
  const intl = useIntl();
  return (
    <Container
      header={
        <Header
          variant="h1"
          description={
            description ||
            intl.formatMessage(
              isOss
                ? messages.installDescriptionOss
                : unverified
                  ? messages.installDescriptionUnverified
                  : messages.installDescriptionActive,
            )
          }
        >
          {featureDisplayName}
        </Header>
      }
    >
      <SpaceBetween size="l">
        <Alert
          type={isOss ? 'info' : unverified ? 'warning' : 'success'}
          header={
            <FormattedMessage
              {...(isOss ? messages.readyToInstall : unverified ? messages.subscriptionNotVerified : messages.subscriptionActive)}
            />
          }
          // Same action as the installed-and-active banner. This screen states the
          // subscription is active, so it owes the customer the same route to
          // managing it — not installing the stack yet doesn't make the
          // subscription any less real, or any less billable. OSS has none.
          action={isOss ? undefined : <ManageSubscriptionButton />}
        >
          <FormattedMessage
            {...(isOss ? messages.installBodyOss : unverified ? messages.installBodyUnverified : messages.installBodyActive)}
            values={{ b: bold, name: featureDisplayName }}
          />
        </Alert>
        {terraformUnavailable ? (
          <Alert type="info" header={<FormattedMessage {...terraformMessages.unavailableHeader} />} data-testid="terraform-unavailable">
            <TerraformUnavailableReason reason={terraformUnavailable} />
          </Alert>
        ) : deploymentToolIs(installTool, 'terraform') ? (
          <>
            {errorMessage && (
              <Alert type="error" header={<FormattedMessage {...terraformMessages.installError} />}>
                <TerraformUnavailableReason reason={errorMessage} />
              </Alert>
            )}
            <Box>
              <Button variant="primary" ariaHaspopup="dialog" loading={loading} onClick={onInstall}>
                <FormattedMessage {...terraformMessages.install} />
              </Button>
            </Box>
            <Box color="text-body-secondary">
              <FormattedMessage {...terraformMessages.installHelp} />
            </Box>
          </>
        ) : (
          <>
            {errorMessage && (
              <Alert type="error" header={<FormattedMessage {...messages.launchError} />}>
                {describeServerText(errorMessage, intl)}
              </Alert>
            )}
            <Box>
              <Button variant="primary" ariaHaspopup="dialog" loading={loading} onClick={onInstall}>
                <FormattedMessage {...terraformMessages.cloudFormationInstall} />
              </Button>
            </Box>
            <Box color="text-body-secondary">
              <FormattedMessage {...terraformMessages.cloudFormationInstallHelp} />
            </Box>
          </>
        )}
        <LearnMore docsUrl={docsUrl} />
      </SpaceBetween>
    </Container>
  );
};

/** Installable but not yet installed — non-admin sees this. */
export const AwaitingAdminInstall: React.FC<{
  featureDisplayName: string;
  docsUrl?: string | null;
  isOss?: boolean;
  /** True when access is being allowed without a confirmed subscription. */
  unverified?: boolean;
}> = ({ featureDisplayName, docsUrl, isOss, unverified }) => (
  <Container
    header={
      <Header variant="h1" description={<FormattedMessage {...messages.notInstalledDescription} />}>
        {featureDisplayName}
      </Header>
    }
  >
    <SpaceBetween size="l">
      <Alert
        type="warning"
        header={<FormattedMessage {...messages.awaitingHeader} />}
        // Offered to non-admins too: the subscription is an account-level thing,
        // billed whether or not an IDP admin has got round to installing the
        // stack, and the AWS console enforces its own permissions.
        action={isOss ? undefined : <ManageSubscriptionButton />}
      >
        <FormattedMessage
          {...(isOss ? messages.awaitingBodyOss : unverified ? messages.awaitingBodyUnverified : messages.awaitingBodyActive)}
          values={{ b: bold, name: featureDisplayName }}
        />
      </Alert>
      <LearnMore docsUrl={docsUrl} />
    </SpaceBetween>
  </Container>
);

/** Installed, version matches latest.
 *
 * Deliberately says nothing about the subscription. It used to append the
 * entitlement source — rendering "v0.5.1 — up to date (advisory)" as a third
 * banner in a stack that already disagreed with itself about whether the
 * subscription was active. The version and the subscription are separate facts;
 * the subscription is stated exactly once, by the banner above this one.
 */
export const UpToDateBanner: React.FC<{ version: string }> = ({ version }) => {
  const intl = useIntl();
  return (
    <Alert type="success" statusIconAriaLabel={intl.formatMessage(messages.upToDateIcon)} dismissible={false}>
      <FormattedMessage {...messages.upToDate} values={{ version }} />
    </Alert>
  );
};

/** ACTIVE + installed, newer version available. */
export const UpdateAvailableBanner: React.FC<{
  installedVersion: string;
  latestVersion: string;
  isAdmin: boolean;
  onUpdate?: () => void;
  loading?: boolean;
  /**
   * How this host installs the extension (the catalog's `installTool`, one of the
   * `FeatureDeploymentTool` values); absent or unknown means CloudFormation.
   */
  installTool?: string | null;
  /** On a Terraform host: why the release cannot be installed there; shown in place of the action. */
  terraformUnavailable?: string | null;
}> = ({ installedVersion, latestVersion, isAdmin, onUpdate, loading, installTool, terraformUnavailable }) => (
  <Alert
    type="info"
    header={<FormattedMessage {...messages.updateHeader} values={{ version: latestVersion }} />}
    action={
      isAdmin && onUpdate ? (
        <Button ariaHaspopup="dialog" loading={loading} onClick={onUpdate}>
          <FormattedMessage {...(deploymentToolIs(installTool, 'terraform') ? terraformMessages.update : messages.updateButton)} />
        </Button>
      ) : undefined
    }
  >
    <FormattedMessage {...messages.updateBody} values={{ b: bold, installed: installedVersion, latest: latestVersion }} />
    {!isAdmin && (
      <>
        {' '}
        <FormattedMessage {...messages.askAdminToUpdate} />
      </>
    )}
    {terraformUnavailable && (
      <Box margin={{ top: 'xs' }} data-testid="terraform-unavailable">
        <Box variant="strong">
          <FormattedMessage {...terraformMessages.unavailableHeader} />
        </Box>
        <Box>
          <TerraformUnavailableReason reason={terraformUnavailable} />
        </Box>
      </Box>
    )}
  </Alert>
);

/** EXPIRED entitlement — feature UI is shown but wrapped in a dimming overlay. */
export const ExpiredBanner: React.FC<{
  featureDisplayName: string;
  marketplaceUrl?: string;
}> = ({ featureDisplayName, marketplaceUrl }) => (
  <Alert
    type="error"
    header={<FormattedMessage {...messages.expiredHeader} />}
    action={
      marketplaceUrl ? (
        <Button iconName="external" href={marketplaceUrl} target="_blank" variant="primary">
          <FormattedMessage {...messages.renew} />
        </Button>
      ) : undefined
    }
  >
    <FormattedMessage {...messages.expiredBody} values={{ b: bold, name: featureDisplayName }} />
  </Alert>
);

/** Human-friendly rendering of an ISO-8601 timestamp (falls back to raw string on parse failure). */
function formatDate(iso: string | null, locale: Locale): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return formatDateTime(d, locale);
}

/**
 * ACTIVE + installed status banner — renders above the feature UI.
 *
 * Shows the subscription source (marketplace | simulator) and expiry, plus an
 * admin-only "Cancel Subscription" button that invokes `unsubscribeFeature`
 * server-side (flips entitlement to EXPIRED).
 */
/**
 * Shown when the host is granting access to a PAID extension without having
 * verified a subscription — `auto` (checks off), `advisory` (check unreachable,
 * allowed rather than locked out), or `simulated` (aimed at a simulator).
 *
 * This state is otherwise invisible: the page looks identical to a real
 * subscription. Making it visible is the point — it removes the plausible
 * deniability of running a paid extension unsubscribed by accident, and it tells
 * an admin who *is* paying that their entitlement isn't being confirmed (usually
 * a missing `aws-marketplace:SearchAgreements` permission) so they can fix it.
 *
 * This is the ONLY subscription banner an unverified state renders. It used to
 * appear directly above a green `ActiveSubscriptionBanner` reading "Subscription
 * active", so the page asserted both "not verified" and "active" at once — worse
 * than either alone, and it made the extension's own honest "no subscription
 * found" panel read as a third opinion rather than the answer. Hence the header
 * states what actually happened and names the source, and
 * `FeaturePage` renders the two banners mutually exclusively.
 *
 * Deliberately a warning, not an error, and it blocks nothing: the host gate is
 * advisory by design, and blocking here would lock out a paying customer whenever
 * the Marketplace API had a bad day.
 */
export const UnverifiedSubscriptionBanner: React.FC<{
  featureDisplayName: string;
  /** The reported source, shown verbatim so the page agrees with `entitlementSource`. */
  source: FeatureEntitlement['source'];
  /** Why it's unverified — from `unverifiedReason(source)`. */
  reason: string;
  /** Optional operator note from `licenseModeMismatchNote()`. */
  mismatchNote?: string | null;
  /** The listing, so an admin can go and subscribe properly. */
  marketplaceUrl?: string;
  /**
   * Admin-only, simulator-backed subscriptions only. The Cancel action lives
   * HERE rather than on a second banner: this is the only subscription banner an
   * unverified state renders, so the action has to travel with it or the
   * simulator dev loop loses its off switch.
   */
  canCancel?: boolean;
  onCancel?: () => void;
  cancelling?: boolean;
  cancelError?: string | null;
}> = ({ featureDisplayName, source, reason, mismatchNote, marketplaceUrl, canCancel, onCancel, cancelling, cancelError }) => {
  const intl = useIntl();
  return (
    <Alert
      type="warning"
      header={<FormattedMessage {...messages.unverifiedHeader} values={{ source: String(source) }} />}
      statusIconAriaLabel={intl.formatMessage(messages.warningIcon)}
    >
      <SpaceBetween size="s">
        <Box variant="span">
          <FormattedMessage {...messages.unverifiedBody} values={{ b: bold, name: featureDisplayName }} /> {reason}
        </Box>
        {mismatchNote && <Box variant="span">{mismatchNote}</Box>}
        {(marketplaceUrl || (canCancel && onCancel)) && (
          <Box>
            <SpaceBetween direction="horizontal" size="s">
              {marketplaceUrl && (
                <Button iconName="external" href={marketplaceUrl} target="_blank">
                  <FormattedMessage {...messages.viewSubscriptionOnMarketplace} />
                </Button>
              )}
              {canCancel && onCancel && (
                <Button loading={cancelling} onClick={onCancel}>
                  <FormattedMessage {...messages.cancelSubscription} />
                </Button>
              )}
            </SpaceBetween>
          </Box>
        )}
        {cancelError && (
          <Alert type="error" header={<FormattedMessage {...messages.cancelError} />}>
            {cancelError}
          </Alert>
        )}
      </SpaceBetween>
    </Alert>
  );
};

export const ActiveSubscriptionBanner: React.FC<{
  entitlement: FeatureEntitlement;
  /**
   * Optional operator note from `licenseModeMismatchNote()`. A stale catalog entry
   * is worth saying even when the subscription itself verified fine — otherwise
   * the only place it appears is the resolver's logs.
   */
  mismatchNote?: string | null;
  /** Admin-only: if true, render the Cancel Subscription button. */
  canCancel?: boolean;
  /** Click handler wired to useUnsubscribeFeature. */
  onCancel?: () => void;
  /** Loading indicator for the Cancel button. */
  cancelling?: boolean;
  /** Error string from the last cancel attempt (if any). */
  cancelError?: string | null;
}> = ({ entitlement, mismatchNote, canCancel, onCancel, cancelling, cancelError }) => {
  const { locale } = useFormatters();
  const intl = useIntl();
  const expires = formatDate(entitlement.expiresAt ?? null, locale);
  // The authority, named the way the customer knows it. The raw
  // `marketplace-live` identifier belongs in the *unverified* banner, where
  // naming the exact mode is the whole point; a confirmed subscription should say
  // which product it came from.
  const source = sourceDisplayLabel(entitlement.source ?? undefined, intl);
  // One line. The source used to occupy a second row as "Source:
  // marketplace-live"; parenthesising it into the header says the same thing in
  // the space the status already took.
  const header = expires
    ? intl.formatMessage(messages.activeHeaderExpires, { source, expires })
    : intl.formatMessage(messages.activeHeader, { source });
  const showBody = !!mismatchNote || !!cancelError;
  return (
    <Alert
      type="success"
      header={header}
      statusIconAriaLabel={intl.formatMessage(messages.activeIcon)}
      action={
        // "Manage subscription" points at the buyer's own AWS Marketplace
        // console, the only place a real subscription can be inspected, changed
        // or cancelled. It lives in the action slot so the banner stays one line.
        // The in-UI Cancel button drives `unsubscribeFeature`, which only works
        // against the simulator, so it is still offered for simulated grants
        // only (see `canCancelSubscription` in FeaturePage).
        <SpaceBetween direction="horizontal" size="xs">
          <ManageSubscriptionButton />
          {canCancel && onCancel && (
            <Button loading={cancelling} onClick={onCancel}>
              <FormattedMessage {...messages.cancelSubscription} />
            </Button>
          )}
        </SpaceBetween>
      }
    >
      {/* Normally renders nothing — these are the exceptional cases they name. */}
      {showBody && (
        <SpaceBetween size="s">
          {mismatchNote && <Box variant="span">{mismatchNote}</Box>}
          {cancelError && (
            <Alert type="error" header={<FormattedMessage {...messages.cancelError} />}>
              {cancelError}
            </Alert>
          )}
        </SpaceBetween>
      )}
    </Alert>
  );
};

/** Generic loading block (used while entitlement/install state resolve). */
export const LoadingBlock: React.FC = () => (
  <Box textAlign="center" padding="xxl">
    <Spinner size="large" />
    <Box padding="s" color="text-body-secondary">
      <FormattedMessage {...messages.checkingSubscription} />
    </Box>
  </Box>
);
