// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { useParams } from 'react-router';
import { Badge, Box, HelpPanel, Icon, SpaceBetween, StatusIndicator } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type MessageTag, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import useCatalogFeatures from '../../hooks/use-catalog-features';
import useInstalledFeatures from '../../hooks/use-installed-features';
import { resolveFeatureDocsUrl } from './feature-docs-url';
import { extensionDisplayName } from './catalog-translations';
import { catalogSourceIs } from '../../types/feature-platform';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

type Bold = { readonly b: MessageTag };

/** Renders a `<b>...</b>` element value: a term or a control named inside a sentence. */
const bold = (chunks: React.ReactNode[]): React.JSX.Element => <b>{chunks}</b>;

const messages = defineMessages<{
  updateAvailable: NoMessageValues;
  ready: NoMessageValues;
  notInRegion: NoMessageValues;
  notInstalled: NoMessageValues;
  selectedExtension: NoMessageValues;
  awsMarketplace: NoMessageValues;
  openSource: NoMessageValues;
  installedVersion: { readonly version: string };
  requiresSubscription: NoMessageValues;
  learnMore: NoMessageValues;
  title: NoMessageValues;
  docsFeaturePlatform: NoMessageValues;
  docsDeveloperGuide: NoMessageValues;
  intro: NoMessageValues;
  twoKinds: NoMessageValues;
  kindOss: Bold;
  kindMarketplace: Bold;
  lifecycle: NoMessageValues;
  stepSubscribe: Bold;
  stepInstall: Bold;
  stepReady: Bold;
  stepUpdate: Bold;
  navigationNote: Bold;
}>({
  updateAvailable: {
    id: 'featurePage.help.updateAvailable',
    defaultMessage: 'Update available',
    description:
      'Status, in the Selected extension section of the Extensions help panel, of an installed extension whose catalog has a newer version.',
  },
  ready: {
    id: 'featurePage.help.ready',
    defaultMessage: 'Ready',
    description: 'Status, in the Selected extension section of the Extensions help panel, of an installed, up-to-date extension.',
  },
  notInRegion: {
    id: 'featurePage.help.notInRegion',
    defaultMessage: 'Not available in this Region',
    description:
      'Status, in the Selected extension section of the Extensions help panel, of an extension not published for the AWS Region of this deployment.',
  },
  notInstalled: {
    id: 'featurePage.help.notInstalled',
    defaultMessage: 'Not installed',
    description: 'Status, in the Selected extension section of the Extensions help panel, of an extension that is not installed.',
  },
  selectedExtension: {
    id: 'featurePage.help.selectedExtension',
    defaultMessage: 'Selected extension',
    description: "Heading of the help panel's section about the extension whose page is open.",
  },
  awsMarketplace: {
    id: 'featurePage.help.awsMarketplace',
    defaultMessage: 'AWS Marketplace',
    description: 'Badge beside the name of a paid extension in the Extensions help panel. Product name.',
  },
  openSource: {
    id: 'featurePage.help.openSource',
    defaultMessage: 'Open source',
    description: 'Badge beside the name of an open-source extension in the Extensions help panel.',
  },
  installedVersion: {
    id: 'featurePage.help.installedVersion',
    defaultMessage: 'Installed v{version}',
    description:
      'Line in the Selected extension section of the Extensions help panel. {version} is the installed version number, such as 1.2.0.',
  },
  requiresSubscription: {
    id: 'featurePage.help.requiresSubscription',
    defaultMessage: 'Requires an AWS Marketplace subscription.',
    description: 'Line in the Selected extension section of the Extensions help panel for a paid extension that is not installed.',
  },
  learnMore: {
    id: 'featurePage.help.learnMore',
    defaultMessage: 'Learn more',
    description: "Link to the selected extension's documentation, and heading of the documentation links, in the Extensions help panel.",
  },
  title: {
    id: 'featurePage.help.title',
    defaultMessage: 'Extensions',
    description: 'Heading of the help panel of the Extensions pages.',
  },
  docsFeaturePlatform: {
    id: 'featurePage.help.docsFeaturePlatform',
    defaultMessage: 'Feature Platform',
    description:
      'Link, in the Extensions help panel, to the documentation page of the Feature Platform, the framework extensions are built on.',
  },
  docsDeveloperGuide: {
    id: 'featurePage.help.docsDeveloperGuide',
    defaultMessage: 'Developer Guide — build an extension',
    description: 'Link, in the Extensions help panel, to the documentation page on building an extension.',
  },
  intro: {
    id: 'featurePage.help.intro',
    defaultMessage:
      'Extensions are installable add-ons that extend the IDP Accelerator. Each runs as its own CloudFormation stack in this account and appears here once installed.',
    description: 'First paragraph of the Extensions help panel. IDP Accelerator is the product name.',
  },
  twoKinds: {
    id: 'featurePage.help.twoKinds',
    defaultMessage: 'Two kinds',
    description: 'Heading, in the Extensions help panel, of the list of the two kinds of extension.',
  },
  kindOss: {
    id: 'featurePage.help.kindOss',
    defaultMessage:
      '<b>Open source</b> — bundled with the accelerator and installable directly, at no additional cost beyond the AWS resources they create.',
    description:
      'Item of the Two kinds list in the Extensions help panel. <b>Open source</b> is the name of the kind, as its badge shows it.',
  },
  kindMarketplace: {
    id: 'featurePage.help.kindMarketplace',
    defaultMessage:
      '<b>AWS Marketplace</b> — paid extensions delivered via an AWS Marketplace subscription. Subscribe on the listing, then install the extension into this stack.',
    description:
      'Item of the Two kinds list in the Extensions help panel. <b>AWS Marketplace</b> is the name of the kind, as its badge shows it.',
  },
  lifecycle: {
    id: 'featurePage.help.lifecycle',
    defaultMessage: 'Lifecycle',
    description: 'Heading, in the Extensions help panel, of the list of the steps of an extension, from subscribing to updating.',
  },
  stepSubscribe: {
    id: 'featurePage.help.stepSubscribe',
    defaultMessage:
      '<b>Subscribe</b> — for a Marketplace extension, start an AWS Marketplace subscription before installing. You accept pricing, the seller licence terms, and the AWS Customer Agreement on the listing.',
    description:
      "Item of the Lifecycle list in the Extensions help panel. <b>Subscribe</b> names the button on a paid extension's page. AWS Customer Agreement is the name of a document.",
  },
  stepInstall: {
    id: 'featurePage.help.stepInstall',
    defaultMessage:
      "<b>Install</b> — launch the extension's CloudFormation stack into this account. It registers itself back to this UI once deployed.",
    description: "Item of the Lifecycle list in the Extensions help panel. <b>Install</b> names the button on an extension's page.",
  },
  stepReady: {
    id: 'featurePage.help.stepReady',
    defaultMessage: "<b>Ready</b> — installed and up to date; the extension's own page is live.",
    description:
      'Item of the Lifecycle list in the Extensions help panel. <b>Ready</b> is the status shown above, under Selected extension.',
  },
  stepUpdate: {
    id: 'featurePage.help.stepUpdate',
    defaultMessage:
      '<b>Update</b> — a newer version is available. Updating relaunches the same CloudFormation stack, so the extension is upgraded in place rather than installed a second time.',
    description:
      "Item of the Lifecycle list in the Extensions help panel. <b>Update</b> names the button on an installed extension's page.",
  },
  navigationNote: {
    id: 'featurePage.help.navigationNote',
    defaultMessage:
      "Most extensions appear in the navigation; open <b>Browse catalog</b> to see the full catalog, including reference samples that don't get a navigation entry until installed. From an extension's page an admin can subscribe, install or update it, or open its documentation. Marketplace extensions are published per Region — one that isn't available in this stack's Region says so on its page instead of offering an install.",
    description:
      'Last paragraph of the Extensions help panel. <b>Browse catalog</b> names the first link of the Extensions section of the side navigation.',
  },
});

/**
 * Info (Tools) panel for the Extensions section — the standard right-side
 * `(i)` panel. Always shows the Extensions overview; when the user is on a
 * specific feature page (`/features/:featureId`) it additionally shows a
 * "Selected extension" section with that feature's name, status, description,
 * and a Learn more link.
 */
const FeaturesToolsPanel = (): React.JSX.Element => {
  const { featureId } = useParams<{ featureId?: string }>();
  const { byId: catalogById } = useCatalogFeatures();
  const { byId: installedById } = useInstalledFeatures();

  const catalog = featureId ? catalogById(featureId) : undefined;
  const installed = featureId ? installedById(featureId) : undefined;

  let selected: React.ReactNode = null;
  if (featureId) {
    const displayName = extensionDisplayName(installed, catalog, featureId);
    const isMarketplace = catalogSourceIs(catalog?.source, 'marketplace');
    const description = catalog?.description ?? null;
    const docsUrl = resolveFeatureDocsUrl(catalog ?? null);

    // Lifecycle status, mirroring the nav badges — and, like the nav, saying only
    // what this panel actually knows.
    //
    // It used to read "Subscribe to install" for any uninstalled marketplace
    // extension. That inference is wrong for exactly the customer it matters to:
    // someone who has already paid, and only needs to launch the stack, was told
    // to go and subscribe. The panel cannot know — it is built from
    // listCatalogFeatures + listInstalledFeatures, and neither carries an
    // entitlement verdict. That verdict comes from `checkFeatureEntitlement`,
    // which for a `marketplace-live` extension calls the AWS Marketplace
    // Agreement API; the feature page next to this panel has already made that
    // call and shows the answer. Mounting `useFeatureEntitlement` here as well
    // would duplicate a real Marketplace API call just to word one status line.
    //
    // So the status states installed-or-not, and the subscription requirement is
    // stated separately below as the property of the *extension* that it is —
    // same split, and same wording, as the nav's hover text.
    let status: { label: TypedMessageDescriptor<NoMessageValues>; type: 'success' | 'info' | 'pending' | 'warning' };
    if (installed) {
      status = installed.updateAvailable ? { label: messages.updateAvailable, type: 'info' } : { label: messages.ready, type: 'success' };
    } else if (catalog?.availableInRegion === false) {
      // Not published for this Region: it cannot be installed here at all, which
      // outranks anything else the panel might say about installing it.
      status = { label: messages.notInRegion, type: 'warning' };
    } else {
      status = { label: messages.notInstalled, type: 'pending' };
    }

    selected = (
      <div>
        <h3>
          <FormattedMessage {...messages.selectedExtension} />
        </h3>
        <SpaceBetween size="s">
          <Box>
            <SpaceBetween direction="horizontal" size="xs">
              <b>{displayName}</b>
              <Badge color={isMarketplace ? 'grey' : 'blue'}>
                <FormattedMessage {...(isMarketplace ? messages.awsMarketplace : messages.openSource)} />
              </Badge>
            </SpaceBetween>
          </Box>
          <StatusIndicator type={status.type}>
            <FormattedMessage {...status.label} />
          </StatusIndicator>
          {installed && (
            <Box color="text-body-secondary">
              <FormattedMessage {...messages.installedVersion} values={{ version: installed.installedVersion }} />
            </Box>
          )}
          {/* A property of the extension, straight from the catalog — NOT a claim
              about whether this customer has a subscription, which the panel
              can't see. Dropped once installed: by then it's noise. */}
          {isMarketplace && !installed && (
            <Box color="text-body-secondary">
              <FormattedMessage {...messages.requiresSubscription} />
            </Box>
          )}
          {description && <Box>{description}</Box>}
          {docsUrl && (
            <Box>
              <a href={docsUrl} target="_blank" rel="noopener noreferrer">
                <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
              </a>
            </Box>
          )}
        </SpaceBetween>
        <hr />
      </div>
    );
  }

  return (
    <HelpPanel
      header={
        <h2>
          <FormattedMessage {...messages.title} />
        </h2>
      }
      footer={
        <div>
          <h3>
            <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
          </h3>
          <ul>
            <li>
              <a href={`${DOCS_BASE_URL}/feature-platform/`} target="_blank" rel="noopener noreferrer">
                <FormattedMessage {...messages.docsFeaturePlatform} />
              </a>
            </li>
            <li>
              <a href={`${DOCS_BASE_URL}/feature-platform-developer-guide/`} target="_blank" rel="noopener noreferrer">
                <FormattedMessage {...messages.docsDeveloperGuide} />
              </a>
            </li>
          </ul>
        </div>
      }
    >
      {selected}
      <div>
        <p>
          <FormattedMessage {...messages.intro} />
        </p>
        <h3>
          <FormattedMessage {...messages.twoKinds} />
        </h3>
        <ul>
          <li>
            <FormattedMessage {...messages.kindOss} values={{ b: bold }} />
          </li>
          <li>
            <FormattedMessage {...messages.kindMarketplace} values={{ b: bold }} />
          </li>
        </ul>
        <h3>
          <FormattedMessage {...messages.lifecycle} />
        </h3>
        <ul>
          <li>
            <FormattedMessage {...messages.stepSubscribe} values={{ b: bold }} />
          </li>
          <li>
            <FormattedMessage {...messages.stepInstall} values={{ b: bold }} />
          </li>
          <li>
            <FormattedMessage {...messages.stepReady} values={{ b: bold }} />
          </li>
          <li>
            <FormattedMessage {...messages.stepUpdate} values={{ b: bold }} />
          </li>
        </ul>
        <p>
          <FormattedMessage {...messages.navigationNote} values={{ b: bold }} />
        </p>
      </div>
    </HelpPanel>
  );
};

export default FeaturesToolsPanel;
