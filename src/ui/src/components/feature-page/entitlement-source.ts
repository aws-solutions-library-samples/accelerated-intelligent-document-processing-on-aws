// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { createIntl, defineMessages, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import type { FeatureEntitlement, FeatureEntitlementSource, FeatureEntitlementState } from '../../types/feature-platform';
import { entitlementSourceIs, licenseModeIs } from '../../types/feature-platform';

/**
 * The wire value: a schema `String`, so any string. The tables and comparisons
 * below are typed with `FeatureEntitlementSource`, so a misspelled source in them
 * is a compile error rather than a grant that silently reads as verified.
 */
type Source = FeatureEntitlement['source'];

/**
 * The only source that represents a **real** subscription check.
 *
 * `marketplace-live` calls the buyer-side AWS Marketplace Agreement API against
 * real AWS. It is reported ONLY when no `AWS_ENDPOINT_URL_MARKETPLACE_*`
 * override is in effect: `check_feature_entitlement` derives the source from the
 * endpoint rather than from the `SubscriptionMode` parameter, so a
 * simulator-backed check reports `simulated` however the stack is configured.
 * (It previously copied the parameter, which let a stack pointed at a simulator
 * report simulator answers as a verified live Marketplace check — the exact
 * bypass this module exists to surface.)
 *
 * Deliberately EXCLUDED, and each exclusion is load-bearing:
 *  - `simulated`  — the seller-side GetEntitlements path, whether aimed at the
 *                   bundled simulator or an admin-supplied endpoint. That API
 *                   returns 200-with-an-empty-list from a buyer account, so it
 *                   cannot verify anything against real AWS. Treating it as
 *                   verified let a production host be pointed at a fake
 *                   Marketplace and report a *verified* subscription with no
 *                   warning and no metric — a silent bypass of exactly the kind
 *                   this module exists to surface.
 *  - `auto`       — entitlement checks are switched off for the whole stack.
 *  - `advisory`   — the live check was unreachable, so the host allowed rather
 *                   than locking out a possibly-paying customer. An
 *                   allow-on-error is not evidence of a subscription.
 *  - `none`       — no product code registered for the feature.
 *
 * `oss` is excluded too: open-source extensions have no Marketplace contract, so
 * "verified subscription" is not a meaningful claim about them. Callers that care
 * about OSS should branch on `source === 'oss'` explicitly rather than reading
 * this as "unlicensed".
 */
const CHECKED_SOURCES: ReadonlySet<Source> = new Set<FeatureEntitlementSource>(['marketplace-live']);

/**
 * Every source the host documents, keyed by the vocabulary type so that a value
 * added to `FeatureEntitlementSource` must be added here too or the build fails.
 */
const DOCUMENTED_SOURCES: Readonly<Record<FeatureEntitlementSource, true>> = {
  'marketplace-live': true,
  simulated: true,
  advisory: true,
  auto: true,
  oss: true,
  none: true,
};

const isEntitlementSource = (value: string): value is FeatureEntitlementSource =>
  Object.prototype.hasOwnProperty.call(DOCUMENTED_SOURCES, value);

/**
 * The wire `source` as the documented vocabulary an extension's context carries.
 *
 * The schema field is a plain `String`, so a server value outside the vocabulary
 * would otherwise reach an extension as a source it was never told about. Such a
 * value, and a missing one, become `none`: no subscription the host can vouch for.
 */
export function toEntitlementSource(value: Source | null | undefined): FeatureEntitlementSource {
  return typeof value === 'string' && isEntitlementSource(value) ? value : 'none';
}

export function isVerifiedEntitlement(state: FeatureEntitlementState | undefined, source: Source | undefined): boolean {
  return state === 'ACTIVE' && !!source && CHECKED_SOURCES.has(source);
}

/**
 * Human-readable name for the authority that answered the subscription check.
 *
 * The raw values are internal identifiers (`marketplace-live`, `simulated`, …).
 * They belong in the unverified banner, where naming the exact mode is the whole
 * point, but a customer reading a confirmed subscription should see the product
 * they bought it from — "AWS Marketplace", not `marketplace-live`.
 *
 * Unknown values fall through verbatim rather than being hidden: a source we
 * don't recognise is worth seeing raw.
 */
const messages = defineMessages<{
  sourceMarketplaceLive: NoMessageValues;
  sourceSimulated: NoMessageValues;
  sourceAdvisory: NoMessageValues;
  sourceAuto: NoMessageValues;
  sourceOss: NoMessageValues;
  sourceNone: NoMessageValues;
  sourceUnknown: NoMessageValues;
  reasonAuto: NoMessageValues;
  reasonAdvisory: NoMessageValues;
  reasonSimulated: NoMessageValues;
  reasonOther: NoMessageValues;
  mismatchLiveVsSimulated: NoMessageValues;
  mismatch: { readonly declared: string; readonly inCatalog: string };
  unknownAuthority: NoMessageValues;
  unknownMode: NoMessageValues;
}>({
  sourceMarketplaceLive: {
    id: 'featurePage.entitlement.sourceMarketplaceLive',
    defaultMessage: 'AWS Marketplace',
    description:
      'Name of the authority that confirmed an extension subscription, in parentheses in the "Subscription active" banner on its page: real AWS Marketplace. Product name.',
  },
  sourceSimulated: {
    id: 'featurePage.entitlement.sourceSimulated',
    defaultMessage: 'Marketplace simulator',
    description:
      'Name of the authority that answered an extension subscription check, in parentheses in the "Subscription active" banner: a development stand-in for AWS Marketplace.',
  },
  sourceAdvisory: {
    id: 'featurePage.entitlement.sourceAdvisory',
    defaultMessage: 'unconfirmed',
    description:
      'Shown in parentheses in the "Subscription active" banner when the AWS Marketplace check could not be completed and access was allowed anyway. Lowercase, as it sits inside parentheses.',
  },
  sourceAuto: {
    id: 'featurePage.entitlement.sourceAuto',
    defaultMessage: 'checks disabled',
    description:
      'Shown in parentheses in the "Subscription active" banner when subscription checks are turned off for the deployment. Lowercase, as it sits inside parentheses.',
  },
  sourceOss: {
    id: 'featurePage.entitlement.sourceOss',
    defaultMessage: 'open source',
    description:
      'Shown in parentheses in the "Subscription active" banner for an open-source extension. Lowercase, as it sits inside parentheses.',
  },
  sourceNone: {
    id: 'featurePage.entitlement.sourceNone',
    defaultMessage: 'not checked',
    description:
      'Shown in parentheses in the "Subscription active" banner when no subscription check applies to the extension. Lowercase, as it sits inside parentheses.',
  },
  sourceUnknown: {
    id: 'featurePage.entitlement.sourceUnknown',
    defaultMessage: 'unknown',
    description:
      'Shown in parentheses in the "Subscription active" banner when the server named no authority for the subscription check. Lowercase, as it sits inside parentheses.',
  },
  reasonAuto: {
    id: 'featurePage.entitlement.reasonAuto',
    defaultMessage:
      'Subscription checks are turned off for this deployment (FeaturePlatformSubscriptionMode=auto), so every extension is treated as subscribed.',
    description:
      'Why an extension is allowed without a verified subscription, in the warning banner on its page. FeaturePlatformSubscriptionMode=auto is a stack parameter setting and stays as written.',
  },
  reasonAdvisory: {
    id: 'featurePage.entitlement.reasonAdvisory',
    defaultMessage:
      "The AWS Marketplace subscription check could not be completed, so access was allowed rather than blocking a subscription you may hold. Either the host is missing the aws-marketplace:SearchAgreements permission, or it is calling the Agreement API in a Region that doesn't host it (MarketplaceAgreementRegion must be us-east-1). The resolver's CloudWatch logs name which.",
    description:
      'Why an extension is allowed without a verified subscription, in the warning banner on its page. aws-marketplace:SearchAgreements is an IAM permission, Agreement API an AWS API name, MarketplaceAgreementRegion a stack parameter and us-east-1 a Region code; all stay as written.',
  },
  reasonSimulated: {
    id: 'featurePage.entitlement.reasonSimulated',
    defaultMessage:
      'This deployment is pointed at a marketplace simulator or a custom entitlement endpoint (FeaturePlatformSimulatorEndpoint), not real AWS Marketplace, so the subscription shown here is simulated. Expected in development; not expected in production.',
    description:
      'Why an extension is allowed without a verified subscription, in the warning banner on its page. FeaturePlatformSimulatorEndpoint is a stack parameter and stays as written.',
  },
  reasonOther: {
    id: 'featurePage.entitlement.reasonOther',
    defaultMessage: 'The subscription state for this extension was not verified.',
    description:
      'Why an extension is allowed without a verified subscription, in the warning banner on its page, when no more specific reason is known.',
  },
  mismatchLiveVsSimulated: {
    id: 'featurePage.entitlement.mismatchLiveVsSimulated',
    defaultMessage:
      'This extension requires a real AWS Marketplace subscription, but this stack’s catalog lists it for simulator development. The host is checking real AWS Marketplace to match the extension; update the catalog entry (licenseMode) to agree.',
    description:
      "Note for an operator in the subscription banner of an extension's page, when the extension checks real AWS Marketplace but the stack's catalog entry says simulator. licenseMode is a catalog field name and stays as written.",
  },
  mismatch: {
    id: 'featurePage.entitlement.mismatch',
    defaultMessage:
      'This extension enforces its subscription against {declared}, but this stack’s catalog lists it as {inCatalog}. The host is following the extension; update the catalog entry (licenseMode) to agree.',
    description:
      "Note for an operator in the subscription banner of an extension's page, when the extension and the stack's catalog name different subscription authorities. {declared} and {inCatalog} are identifiers such as marketplace-live or simulated, or the unknown-authority wording. licenseMode is a catalog field name and stays as written.",
  },
  unknownAuthority: {
    id: 'featurePage.entitlement.unknownAuthority',
    defaultMessage: 'an unknown authority',
    description:
      'Stands in for {declared} in the note "This extension enforces its subscription against {declared}, ..." when the extension names no authority.',
  },
  unknownMode: {
    id: 'featurePage.entitlement.unknownMode',
    defaultMessage: 'unknown',
    description:
      'Stands in for {inCatalog} in the note "... this stack’s catalog lists it as {inCatalog}." when the catalog names no authority.',
  },
});

/** Formats the English source text for callers that pass no `intl`. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

type Formatter = Pick<IntlShape, 'formatMessage'>;

const SOURCE_LABELS: Partial<Record<FeatureEntitlementSource, TypedMessageDescriptor<NoMessageValues>>> = {
  'marketplace-live': messages.sourceMarketplaceLive,
  simulated: messages.sourceSimulated,
  advisory: messages.sourceAdvisory,
  auto: messages.sourceAuto,
  oss: messages.sourceOss,
  none: messages.sourceNone,
};

/** `intl` formats the label in the UI's language; without it the label is English. */
export function sourceDisplayLabel(source: Source | undefined, intl: Formatter = englishIntl): string {
  if (!source) return intl.formatMessage(messages.sourceUnknown);
  const label = (SOURCE_LABELS as Partial<Record<string, TypedMessageDescriptor<NoMessageValues>>>)[source];
  return label ? intl.formatMessage(label) : source;
}

/** Sources that grant access without a real subscription check behind it. */
const UNVERIFIED_SOURCES: ReadonlySet<Source> = new Set<FeatureEntitlementSource>([
  'auto', // checks switched off stack-wide
  'advisory', // live check unreachable, allowed rather than locked out
  'simulated', // seller-side API against a simulator or custom endpoint
]);

/**
 * True when the host is granting access it never really verified.
 *
 * This is the state worth surfacing: it is indistinguishable from a real
 * subscription to anyone reading the page, which is exactly why it must not be
 * silent. It covers simulator-backed modes too — a production host pointed at a
 * simulator is a bypass, and it used to render as a clean "subscription active".
 */
export function isUnverifiedGrant(state: FeatureEntitlementState | undefined, source: Source | undefined): boolean {
  return state === 'ACTIVE' && !!source && UNVERIFIED_SOURCES.has(source);
}

/** Human-readable explanation of why a grant is unverified, in the UI's language when given `intl`. */
export function unverifiedReason(source: Source | undefined, intl: Formatter = englishIntl): string {
  if (entitlementSourceIs(source, 'auto')) return intl.formatMessage(messages.reasonAuto);
  if (entitlementSourceIs(source, 'advisory')) return intl.formatMessage(messages.reasonAdvisory);
  if (entitlementSourceIs(source, 'simulated')) return intl.formatMessage(messages.reasonSimulated);
  return intl.formatMessage(messages.reasonOther);
}

/**
 * Extra sentence for the case where the host and the extension were configured to
 * check different authorities.
 *
 * The host resolves to the EXTENSION's declaration, so its check is already
 * aligned; what is left is an operator problem — the catalog entry is stale or
 * wrong. Returned as a note appended to whichever single banner is already being
 * rendered rather than as a banner of its own: the contradictory-banner stack is
 * exactly what the previous change removed.
 *
 * Deliberately not a block. Two independent gates that can disagree is the
 * original problem in mirror image, and the extension's own gate is the answer.
 */
export function licenseModeMismatchNote(entitlement: FeatureEntitlement | null | undefined, intl: Formatter = englishIntl): string | null {
  if (!entitlement?.licenseModeMismatch) return null;
  const declared = entitlement.declaredLicenseMode;
  const inCatalog = entitlement.catalogLicenseMode;
  if (licenseModeIs(declared, 'marketplace-live') && licenseModeIs(inCatalog, 'simulated')) {
    // The reported case, and the one that actually misleads: the page would
    // otherwise show a simulator-backed subscription the extension will ignore.
    return intl.formatMessage(messages.mismatchLiveVsSimulated);
  }
  return intl.formatMessage(messages.mismatch, {
    declared: declared ?? intl.formatMessage(messages.unknownAuthority),
    inCatalog: inCatalog ?? intl.formatMessage(messages.unknownMode),
  });
}
