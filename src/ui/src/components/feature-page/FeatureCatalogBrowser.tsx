// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useMemo } from 'react';
import { Badge, Box, Container, Header, Link, SpaceBetween, Spinner } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import useCatalogFeatures from '../../hooks/use-catalog-features';
import useInstalledFeatures from '../../hooks/use-installed-features';
import type { CatalogFeature, InstalledFeature } from '../../types/feature-platform';
import { featureDetailHref } from '../../routes/constants';
import { extensionDisplayName } from './catalog-translations';
import { availableRegionsOf } from './install-offer';
import { catalogSourceIs } from '../../types/feature-platform';

const messages = defineMessages<{
  updateAvailable: NoMessageValues;
  installed: NoMessageValues;
  notInRegion: NoMessageValues;
  subscriptionRequired: NoMessageValues;
  availableToInstall: NoMessageValues;
  title: NoMessageValues;
  description: NoMessageValues;
  empty: NoMessageValues;
  availableIn: { readonly regions: string };
  notPublished: NoMessageValues;
}>({
  updateAvailable: {
    id: 'featurePage.catalog.updateAvailable',
    defaultMessage: 'Update available',
    description: 'Badge beside an installed extension, on the Extensions catalog page, whose catalog has a newer version.',
  },
  installed: {
    id: 'featurePage.catalog.installed',
    defaultMessage: 'Installed',
    description: 'Badge beside an installed, up-to-date extension on the Extensions catalog page.',
  },
  notInRegion: {
    id: 'featurePage.catalog.notInRegion',
    defaultMessage: 'Not available in this Region',
    description: 'Badge beside an extension on the Extensions catalog page that is not published for the AWS Region of this deployment.',
  },
  subscriptionRequired: {
    id: 'featurePage.catalog.subscriptionRequired',
    defaultMessage: 'Subscription required',
    description: 'Badge beside an AWS Marketplace extension that is not installed, on the Extensions catalog page.',
  },
  availableToInstall: {
    id: 'featurePage.catalog.availableToInstall',
    defaultMessage: 'Available to install',
    description: 'Badge beside an open-source extension that is not installed, on the Extensions catalog page.',
  },
  title: {
    id: 'featurePage.catalog.title',
    defaultMessage: 'Extensions catalog',
    description: 'Heading of the page that lists every extension, installed and available.',
  },
  description: {
    id: 'featurePage.catalog.description',
    defaultMessage: 'Installable add-ons that extend the IDP Accelerator. Open an extension to install or update it.',
    description: 'Description under the heading of the Extensions catalog page. IDP Accelerator is the product name.',
  },
  empty: {
    id: 'featurePage.catalog.empty',
    defaultMessage: 'No extensions are available in this deployment.',
    description: 'Shown on the Extensions catalog page when it lists no extension.',
  },
  availableIn: {
    id: 'featurePage.catalog.availableIn',
    defaultMessage: 'Available in {regions}. Deploy the accelerator in one of those Regions to install it.',
    description:
      'Note under an extension on the Extensions catalog page that is not published for this Region. {regions} is a comma-separated list of AWS Region codes, such as us-east-1, us-west-2.',
  },
  notPublished: {
    id: 'featurePage.catalog.notPublished',
    defaultMessage: 'This extension is not published for installation in this Region.',
    description: 'Note under an extension on the Extensions catalog page that is not published for any Region this page knows of.',
  },
});

interface BrowserEntry {
  featureId: string;
  displayName: string;
  description: string | null;
  source: 'oss' | 'marketplace';
  installed: InstalledFeature | null;
  /** False only when the catalog says this extension isn't published here. */
  availableInRegion: boolean;
  /** Regions the extension IS published to; empty when not region-scoped. */
  availableRegions: string[];
}

function mergeCatalog(installed: InstalledFeature[], catalog: CatalogFeature[]): BrowserEntry[] {
  const byId = new Map<string, BrowserEntry>();

  for (const f of installed) {
    byId.set(f.featureId, {
      featureId: f.featureId,
      displayName: f.displayName,
      description: null,
      source: 'oss',
      installed: f,
      availableInRegion: true,
      availableRegions: [],
    });
  }

  for (const c of catalog) {
    // An older host doesn't send availableInRegion at all; absent means "no
    // region restriction known", so default to available rather than hiding a
    // working extension behind a warning we can't substantiate.
    const availableInRegion = c.availableInRegion !== false;
    const availableRegions = availableRegionsOf(c);
    const existing = byId.get(c.featureId);
    if (existing) {
      // A translated catalog name replaces the English name the extension registered.
      existing.displayName = extensionDisplayName(existing.installed, c, c.featureId);
      existing.description = c.description ?? null;
      existing.source = catalogSourceIs(c.source, 'marketplace') ? 'marketplace' : 'oss';
      existing.availableRegions = availableRegions;
      // An already-installed extension keeps working even if the catalog no
      // longer lists this region, so don't flag an install we can see running.
      existing.availableInRegion = existing.installed ? true : availableInRegion;
    } else {
      byId.set(c.featureId, {
        featureId: c.featureId,
        displayName: c.displayName,
        description: c.description ?? null,
        source: catalogSourceIs(c.source, 'marketplace') ? 'marketplace' : 'oss',
        installed: null,
        availableInRegion,
        availableRegions,
      });
    }
  }

  return Array.from(byId.values()).sort((a, b) => a.displayName.toLowerCase().localeCompare(b.displayName.toLowerCase()));
}

function statusBadge(entry: BrowserEntry): React.ReactNode {
  if (entry.installed) {
    return entry.installed.updateAvailable ? (
      <Badge color="blue">
        <FormattedMessage {...messages.updateAvailable} />
      </Badge>
    ) : (
      <Badge color="green">
        <FormattedMessage {...messages.installed} />
      </Badge>
    );
  }
  if (!entry.availableInRegion) {
    return (
      <Badge color="red">
        <FormattedMessage {...messages.notInRegion} />
      </Badge>
    );
  }
  return entry.source === 'marketplace' ? (
    <Badge color="grey">
      <FormattedMessage {...messages.subscriptionRequired} />
    </Badge>
  ) : (
    <Badge color="blue">
      <FormattedMessage {...messages.availableToInstall} />
    </Badge>
  );
}

/**
 * The `/features` (no featureId) page: lists every extension — installed and
 * available — with a link to each feature's own page, where an admin can
 * install / update / subscribe. Unlike the side nav, this page ignores
 * `showInNav`, so it's the discovery surface for reference samples and other
 * catalog features that keep themselves off the nav until installed.
 */
const FeatureCatalogBrowser = (): React.JSX.Element => {
  const { features: catalog, loading: catalogLoading } = useCatalogFeatures();
  const { features: installed, loading: installedLoading } = useInstalledFeatures();

  const entries = useMemo(() => mergeCatalog(installed, catalog), [installed, catalog]);
  const intl = useIntl();

  if (catalogLoading || installedLoading) {
    return (
      <Box padding="xxl" textAlign="center">
        <Spinner size="large" />
      </Box>
    );
  }

  return (
    <Container
      header={
        <Header variant="h1" description={intl.formatMessage(messages.description)}>
          <FormattedMessage {...messages.title} />
        </Header>
      }
    >
      {entries.length === 0 ? (
        <Box color="text-body-secondary">
          <FormattedMessage {...messages.empty} />
        </Box>
      ) : (
        <SpaceBetween size="l">
          {entries.map((e) => (
            <Box key={e.featureId}>
              <SpaceBetween size="xs">
                <SpaceBetween direction="horizontal" size="xs">
                  <Link href={featureDetailHref(e.featureId)}>
                    <b>{e.displayName}</b>
                  </Link>
                  {statusBadge(e)}
                </SpaceBetween>
                {e.description && <Box color="text-body-secondary">{e.description}</Box>}
                {!e.availableInRegion && (
                  <Box color="text-status-inactive" fontSize="body-s">
                    {e.availableRegions.length > 0 ? (
                      <FormattedMessage {...messages.availableIn} values={{ regions: e.availableRegions.join(', ') }} />
                    ) : (
                      <FormattedMessage {...messages.notPublished} />
                    )}
                  </Box>
                )}
              </SpaceBetween>
            </Box>
          ))}
        </SpaceBetween>
      )}
    </Container>
  );
};

export default FeatureCatalogBrowser;
